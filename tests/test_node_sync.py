#!/usr/bin/env python3
"""
RED Unit & Contract Tests for Epic #20 Slice 1 (`#43`, `TICK-FEAT-EPIC20-SLIC-A-SYNC`):
- `tools/cli.py` (`edge {node,doctor}` dispatcher) & `bin/edge{,.cmd}` + `pyproject.toml`
- `tools/node/config.py` (deterministic `node_id`, OS alias map, ABAC validation, `.edge-node-owner` lock)
- `tools/node/privacy.py` (`redacted-packet` `node-<sha8>` & PII/secret/path scrubber, `raw-compact` allowlist)
- `tools/node/bus.py` (`LocalBusTransport`, LF-normalized SHA-256 `CONTEXT.md` diff registry)
- `tools/node/delta_sync.py` (newline-aligned cursors, chunk caps, idempotency, truncation/hash reset, rollback)
- `tools/node/cli.py` (`edge node init`, `edge node sync`)
"""

import ast
import gzip
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import tools.cli as root_cli
import tools.common.env as common_env
import tools.doctor.cli as doctor_cli
import tools.gate_cc as gate_cc
import tools.node.bus as node_bus
import tools.node.cli as node_cli
import tools.node.config as node_config
import tools.node.delta_sync as delta_sync
import tools.node.privacy as node_privacy


# ---------------------------------------------------------------------------
# Hermetic Isolation Helpers
# ---------------------------------------------------------------------------


def _isolate_node_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Dict[str, Path]:
    """Isolate EDGE_HOME, brain root, plugin data, and holding bus inside tmp_path."""
    for key in (
        "EDGE_HOME",
        "PLUGIN_DATA",
        "PLUGIN_ROOT",
        "EDGE_PLUGIN_ROOT",
        "EDGE_ANTIGRAVITY_DIR",
        "GEMINI_BRAIN_ROOT",
        "EDGE_WSL_DISTRO",
        "WSL_DISTRO_NAME",
    ):
        monkeypatch.delenv(key, raising=False)

    edge_home = tmp_path / "edge_home"
    plugin_data = tmp_path / "plugin_data"
    ag_dir = tmp_path / "antigravity"
    brain_dir = ag_dir / "brain"
    bus_root = tmp_path / "Edge-Holding-Bus"

    for directory in (
        edge_home,
        plugin_data,
        brain_dir,
        bus_root / "nodes",
        bus_root / "registry",
        bus_root / "shared-distilled",
    ):
        directory.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDGE_HOME", str(edge_home))
    monkeypatch.setenv("PLUGIN_DATA", str(plugin_data))
    monkeypatch.setenv("PLUGIN_ROOT", str(REPO_ROOT))
    monkeypatch.setenv("EDGE_ANTIGRAVITY_DIR", str(ag_dir))
    monkeypatch.setenv("GEMINI_BRAIN_ROOT", str(brain_dir))
    return {
        "edge_home": edge_home,
        "plugin_data": plugin_data,
        "brain_dir": brain_dir,
        "bus_root": bus_root,
    }


def _read_gzip_jsonl(path: Path) -> List[Dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _read_gzip_text(path: Path) -> str:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return fh.read()


def _make_sample_config(
    bus_root: Path,
    *,
    hostname: str = "devbox",
    email_local: str = "alice",
    os_alias: str = "linux",
    privacy_tier: str = "raw-compact",
) -> node_config.NodeConfig:
    return node_config.NodeConfig(
        node_id=f"{hostname}__{email_local}__{os_alias}",
        hostname=hostname,
        email_local=email_local,
        os=os_alias,
        bus_root=str(bus_root),
        captain_email="captain@example.com",
        maintainer_github="maintainer-handle",
        github_org="example-org",
        privacy_tier=privacy_tier,
        channel="stable",
    )


# ---------------------------------------------------------------------------
# 1. Identity & Validation (ABAC) + Fail-Closed Brain Owner Lock
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("detected_mode", "expected_alias"),
    [
        ("windows", "win"),
        ("macos", "mac"),
        ("wsl", "wsl"),
        ("linux", "linux"),
    ],
)
def test_build_node_id_uses_detect_os_mode_and_os_alias_map(
    monkeypatch: pytest.MonkeyPatch,
    detected_mode: str,
    expected_alias: str,
) -> None:
    assert node_config.OS_ALIAS_MAP == {
        "windows": "win",
        "macos": "mac",
        "wsl": "wsl",
        "linux": "linux",
    }
    monkeypatch.setattr(common_env, "detect_os_mode", lambda: detected_mode)
    if hasattr(node_config, "detect_os_mode"):
        monkeypatch.setattr(node_config, "detect_os_mode", lambda: detected_mode)

    node_id = node_config.build_node_id("Dev_Box 01", "Alice_Smith")
    assert node_id == f"dev-box-01__alice-smith__{expected_alias}"
    assert node_config.parse_node_id(node_id) == ("dev-box-01", "alice-smith", expected_alias)


def test_parse_node_id_lossless_roundtrip_and_64_char_boundary() -> None:
    # Exact 64-character canonical node_id must succeed
    host = "h" * 28
    email = "e" * 29
    # 28 + 2 + 29 + 2 + 3 = 64
    exact_64 = f"{host}__{email}__win"
    assert len(exact_64) == 64
    assert node_config.validate_node_id(exact_64) == exact_64
    assert node_config.parse_node_id(exact_64) == (host, email, "win")

    dotted = "work.laptop-1__jane.doe__mac"
    assert node_config.parse_node_id(dotted) == ("work.laptop-1", "jane.doe", "mac")
    assert node_config.build_node_id("work.laptop-1", "jane.doe", os_mode="macos") == dotted


@pytest.mark.parametrize(
    "bad_node_id",
    [
        "",
        "single-segment",
        "two__segments",
        "a__b__win__extra",
        "box..1__alice__win",
        "box__al..ice__linux",
        "../etc__alice__linux",
        "box.__alice__win",
        "box__alice.__mac",
        ".box__alice__win",
        "-box__alice__win",
        "box__-alice__win",
        "h" * 29 + "__" + "e" * 29 + "__win",  # 65 chars -> hard fail >64
        "box__alice__windows",  # raw OS mode instead of alias
        "box__alice__freebsd",  # invalid OS
        "box__alice__darwin",  # invalid OS
        "node-a1b2c3d4",  # redacted ID must be rejected
        "box/sub__alice__win",
        "box\\sub__alice__win",
        "box__alice@corp.com__win",
        "BOX__alice__win",
    ],
)
def test_validate_and_parse_node_id_rejects_invalid_and_abac_violations(bad_node_id: str) -> None:
    with pytest.raises(ValueError):
        node_config.validate_node_id(bad_node_id)
    with pytest.raises(ValueError):
        node_config.parse_node_id(bad_node_id)


def test_parse_node_id_rejects_redacted_sha8_id() -> None:
    redacted = node_privacy.anonymize_node_id("devbox__alice__linux")
    assert redacted.startswith("node-")
    assert len(redacted) == len("node-") + 8
    with pytest.raises(ValueError):
        node_config.parse_node_id(redacted)


def test_build_node_id_hard_fails_when_exceeding_64_chars() -> None:
    with pytest.raises(ValueError):
        node_config.build_node_id("a" * 35, "b" * 30, os_mode="linux")


def test_init_node_config_writes_manifest_and_enforces_fail_closed_brain_owner_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    brain_dir = env["brain_dir"]
    bus_root = env["bus_root"]

    cfg = node_config.init_node_config(
        hostname="Workstation_01",
        email_local="alice.dev",
        bus_root=bus_root,
        os_mode="windows",
        captain_email="captain@example.com",
        maintainer_github="maintainer-gh",
        github_org="edge-org",
        privacy_tier="redacted-packet",
        channel="canary",
        brain_dir=brain_dir,
    )

    assert cfg.node_id == "workstation-01__alice.dev__win"
    assert cfg.os == "win"
    assert cfg.privacy_tier == "redacted-packet"
    assert cfg.channel == "canary"

    manifest_path = env["edge_home"] / "node.json"
    assert manifest_path.is_file()
    loaded = node_config.load_node_config()
    assert loaded.node_id == cfg.node_id
    assert loaded.hostname == "workstation-01"
    assert loaded.email_local == "alice.dev"
    assert loaded.os == "win"
    assert loaded.captain_email == "captain@example.com"
    assert loaded.maintainer_github == "maintainer-gh"
    assert loaded.github_org == "edge-org"
    assert loaded.privacy_tier == "redacted-packet"
    assert loaded.channel == "canary"

    owner_lock = brain_dir / node_config.NODE_OWNER_FILENAME
    assert owner_lock.is_file()
    assert cfg.node_id in owner_lock.read_text(encoding="utf-8")

    # Re-initializing with the SAME node_id is idempotent
    cfg_again = node_config.init_node_config(
        hostname="Workstation_01",
        email_local="alice.dev",
        bus_root=bus_root,
        os_mode="windows",
        brain_dir=brain_dir,
    )
    assert cfg_again.node_id == cfg.node_id

    # Binding a SECOND distinct node_id to the same brain MUST FAIL CLOSED
    with pytest.raises(node_config.NodeOwnerConflictError):
        node_config.init_node_config(
            hostname="Workstation_01",
            email_local="bob.other",
            bus_root=bus_root,
            os_mode="windows",
            brain_dir=brain_dir,
        )

    # Lock file remains bound to original owner
    assert cfg.node_id in owner_lock.read_text(encoding="utf-8")
    assert "bob.other" not in owner_lock.read_text(encoding="utf-8")

    # Corrupt/empty lock file also fails closed
    owner_lock.write_text("", encoding="utf-8")
    with pytest.raises(node_config.NodeOwnerConflictError):
        node_config.lock_brain_owner(brain_dir, cfg.node_id)


# ---------------------------------------------------------------------------
# 2. Pagination, Newline Alignment & Atomic `.jsonl.gz` Output
# ---------------------------------------------------------------------------


def test_sync_deltas_newline_alignment_defers_incomplete_trailing_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    cfg = _make_sample_config(env["bus_root"])
    src = tmp_path / "transcript.jsonl"

    line1 = json.dumps({"session_id": "s1", "seq": 1, "summary": "first"}) + "\n"
    line2 = json.dumps({"session_id": "s1", "seq": 2, "summary": "second"}) + "\n"
    partial_prefix = '{"session_id": "s1", "seq": 3, "summary": "thi'
    partial_suffix = 'rd"}\n'

    src.write_bytes((line1 + line2 + partial_prefix).encode("utf-8"))

    res1 = delta_sync.sync_deltas(cfg, [src])
    assert res1.records_synced == 2
    assert res1.chunks_written == 1
    assert res1.skipped_incomplete_bytes == len(partial_prefix.encode("utf-8"))

    cursors = delta_sync.load_cursors()
    cursor_entry = cursors[str(src.resolve())]
    assert cursor_entry.offset == len((line1 + line2).encode("utf-8"))

    synced1 = _read_gzip_jsonl(res1.chunk_paths[0])
    assert [r["seq"] for r in synced1] == [1, 2]

    # Complete the partial trailing line and re-sync
    with src.open("ab") as fh:
        fh.write(partial_suffix.encode("utf-8"))

    res2 = delta_sync.sync_deltas(cfg, [src])
    assert res2.records_synced == 1
    assert res2.chunks_written == 1
    assert res2.skipped_incomplete_bytes == 0

    synced2 = _read_gzip_jsonl(res2.chunk_paths[0])
    assert [r["seq"] for r in synced2] == [3]
    assert synced2[0]["summary"] == "third"


def test_sync_deltas_caps_chunks_by_max_lines_and_max_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    cfg = _make_sample_config(env["bus_root"])

    # Part A: > 2000 lines forces multiple chunks, each <= 2000 lines
    many_lines_src = tmp_path / "many_lines.jsonl"
    total_lines = delta_sync.MAX_CHUNK_LINES + 5
    many_lines_src.write_text(
        "".join(json.dumps({"session_id": "s-lines", "seq": i}) + "\n" for i in range(total_lines)),
        encoding="utf-8",
    )

    res_lines = delta_sync.sync_deltas(cfg, [many_lines_src])
    assert res_lines.chunks_written >= 2
    assert res_lines.records_synced == total_lines
    decoded_seqs: List[int] = []
    for chunk in res_lines.chunk_paths:
        rows = _read_gzip_jsonl(chunk)
        assert 1 <= len(rows) <= delta_sync.MAX_CHUNK_LINES
        decoded_seqs.extend(r["seq"] for r in rows)
    assert decoded_seqs == list(range(total_lines))

    # Part B: < 2000 lines but > 512KB uncompressed forces multiple chunks, each <= 512KB
    big_bytes_src = tmp_path / "big_bytes.jsonl"
    payload = "x" * 6000
    row_count = 120  # ~720KB > 512KB
    big_bytes_src.write_text(
        "".join(
            json.dumps({"session_id": "s-bytes", "seq": i, "summary": payload}) + "\n"
            for i in range(row_count)
        ),
        encoding="utf-8",
    )

    res_bytes = delta_sync.sync_deltas(cfg, [big_bytes_src])
    assert res_bytes.chunks_written >= 2
    assert res_bytes.records_synced == row_count
    decoded_byte_seqs: List[int] = []
    for chunk in res_bytes.chunk_paths:
        raw_text = _read_gzip_text(chunk)
        assert len(raw_text.encode("utf-8")) <= delta_sync.MAX_CHUNK_BYTES
        rows = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
        decoded_byte_seqs.extend(r["seq"] for r in rows)
    assert decoded_byte_seqs == list(range(row_count))


def test_atomic_gzip_jsonl_uses_tmp_and_os_replace_with_no_tmp_residue(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    transport = node_bus.LocalBusTransport(bus_root)

    replace_calls: List[Tuple[str, str]] = []
    real_replace = os.replace

    def _spy_replace(src: Any, dst: Any) -> None:
        replace_calls.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)

    rel_target = Path("nodes") / "devbox__alice__linux" / "deltas" / "chunk-0001.jsonl.gz"
    lines = [json.dumps({"seq": 1}), json.dumps({"seq": 2})]
    out_path = transport.write_gzip_jsonl_atomic(rel_target, lines)

    assert out_path.is_file()
    assert out_path.name.endswith(".jsonl.gz")
    assert len(replace_calls) == 1
    src_tmp, dst_final = replace_calls[0]
    assert ".tmp" in Path(src_tmp).name
    assert Path(dst_final) == out_path

    # Valid gzip JSONL content and zero .tmp leftovers anywhere under bus_root
    assert _read_gzip_jsonl(out_path) == [{"seq": 1}, {"seq": 2}]
    leftovers = [p for p in bus_root.rglob("*") if ".tmp" in p.name]
    assert leftovers == []


# ---------------------------------------------------------------------------
# 3. Idempotency & Truncation / Header-Hash Reset
# ---------------------------------------------------------------------------


def test_sync_deltas_idempotent_rerun_emits_zero_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    cfg = _make_sample_config(env["bus_root"])
    src = tmp_path / "events.jsonl"
    src.write_text(
        json.dumps({"session_id": "s1", "seq": 1}) + "\n"
        + json.dumps({"session_id": "s1", "seq": 2}) + "\n",
        encoding="utf-8",
    )

    first = delta_sync.sync_deltas(cfg, [src])
    assert first.chunks_written == 1
    assert first.records_synced == 2
    assert first.bytes_written > 0

    bus_files_before = sorted(p for p in env["bus_root"].rglob("*") if p.is_file())

    second = delta_sync.sync_deltas(cfg, [src])
    assert second.chunks_written == 0
    assert second.records_synced == 0
    assert second.bytes_written == 0
    assert second.chunk_paths == []

    bus_files_after = sorted(p for p in env["bus_root"].rglob("*") if p.is_file())
    assert bus_files_after == bus_files_before


def test_sync_deltas_truncation_resets_cursor_to_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    cfg = _make_sample_config(env["bus_root"])
    src = tmp_path / "rotating.jsonl"
    src.write_text(
        "".join(json.dumps({"seq": i, "summary": "long-entry-" + "a" * 40}) + "\n" for i in range(10)),
        encoding="utf-8",
    )

    first = delta_sync.sync_deltas(cfg, [src])
    assert first.records_synced == 10

    # Truncate file to smaller size (< previous offset)
    src.write_text(
        json.dumps({"seq": 100, "summary": "fresh-1"}) + "\n"
        + json.dumps({"seq": 101, "summary": "fresh-2"}) + "\n",
        encoding="utf-8",
    )

    second = delta_sync.sync_deltas(cfg, [src])
    assert len(second.reset_files) == 1
    assert second.records_synced == 2
    assert [r["seq"] for r in _read_gzip_jsonl(second.chunk_paths[0])] == [100, 101]


def test_sync_deltas_header_hash_mismatch_resets_cursor_even_when_file_grows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    cfg = _make_sample_config(env["bus_root"])
    src = tmp_path / "replaced.jsonl"
    src.write_text(
        json.dumps({"seq": 1, "summary": "original-header-alpha"}) + "\n"
        + json.dumps({"seq": 2, "summary": "original-line-two"}) + "\n",
        encoding="utf-8",
    )

    first = delta_sync.sync_deltas(cfg, [src])
    assert first.records_synced == 2

    # Rewrite file with DIFFERENT header AND larger total byte size (size >= old offset)
    src.write_text(
        "".join(
            json.dumps({"seq": 200 + i, "summary": f"rotated-header-beta-{i}"}) + "\n"
            for i in range(5)
        ),
        encoding="utf-8",
    )

    second = delta_sync.sync_deltas(cfg, [src])
    assert len(second.reset_files) == 1
    assert second.records_synced == 5
    assert [r["seq"] for r in _read_gzip_jsonl(second.chunk_paths[0])] == [200, 201, 202, 203, 204]


# ---------------------------------------------------------------------------
# 4. Failure Rollback, Privacy Tiers, LF-SHA256 Context Diff Registry & CLI
# ---------------------------------------------------------------------------


def test_offline_bus_fails_nonzero_without_advancing_sync_cursor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    src = tmp_path / "telemetry.jsonl"
    src.write_text(json.dumps({"seq": 1, "summary": "initial"}) + "\n", encoding="utf-8")

    cfg = node_config.init_node_config(
        hostname="devbox",
        email_local="alice",
        bus_root=bus_root,
        os_mode="linux",
        brain_dir=env["brain_dir"],
    )
    first = delta_sync.sync_deltas(cfg, [src])
    assert first.records_synced == 1

    cursor_file = delta_sync.get_cursor_path()
    assert cursor_file.is_file()
    cursor_snapshot = cursor_file.read_bytes()

    # Append a new record, then point at an offline/unmounted bus root
    with src.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"seq": 2, "summary": "pending-while-offline"}) + "\n")

    offline_bus = tmp_path / "unmounted-drive-offline"
    offline_cfg = _make_sample_config(offline_bus)

    with pytest.raises(node_bus.BusOfflineError):
        delta_sync.sync_deltas(offline_cfg, [src])
    assert cursor_file.read_bytes() == cursor_snapshot

    # CLI `edge node sync --bus-root <offline>` must exit non-zero and keep cursor untouched
    rc = node_cli.main(["sync", "--source", str(src), "--bus-root", str(offline_bus)])
    assert rc != 0
    assert cursor_file.read_bytes() == cursor_snapshot


def test_privacy_redacted_packet_anonymizes_node_and_scrubs_pii_secrets_and_home_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    raw_node_id = "workstation__alice.personal__win"
    expected_anon = f"node-{hashlib.sha256(raw_node_id.encode('utf-8')).hexdigest()[:8]}"

    assert node_privacy.anonymize_node_id(raw_node_id) == expected_anon
    assert node_privacy.anonymize_node_id(raw_node_id) == expected_anon  # deterministic

    raw_record: Dict[str, Any] = {
        "node_id": raw_node_id,
        "session_id": "sess-123",
        "project_slug": "edge-plugin",
        "summary": (
            "Contact alice.personal@corp.example.com or bob@gmail.com; "
            "token ghp_1234567890abcdef1234567890abcdef1234 "
            "and sk-proj-abc1234567890SECRETKEY "
            "and Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
            "and GITHUB_TOKEN=gho_secretToken999999999999"
        ),
        "paths": [
            r"C:\Users\alice\Projects\edge\main.py",
            "/Users/alice/workspace/edge/app.py",
            "/home/alice/.config/edge/secret.json",
        ],
    }
    original_copy = json.loads(json.dumps(raw_record))

    scrubbed = node_privacy.scrub_record(raw_record, privacy_tier="redacted-packet")
    assert raw_record == original_copy  # must not mutate input
    assert scrubbed["node_id"] == expected_anon

    serialized = json.dumps(scrubbed)
    for forbidden in (
        "alice.personal",
        "alice.personal@corp.example.com",
        "bob@gmail.com",
        "ghp_1234567890abcdef1234567890abcdef1234",
        "sk-proj-abc1234567890SECRETKEY",
        "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "gho_secretToken999999999999",
        r"C:\Users\alice",
        "C:\\\\Users\\\\alice",
        "/Users/alice",
        "/home/alice",
    ):
        assert forbidden not in serialized

    # End-to-end sync_deltas with privacy_tier="redacted-packet"
    src = tmp_path / "pii_source.jsonl"
    src.write_text(json.dumps(raw_record) + "\n", encoding="utf-8")
    cfg = _make_sample_config(
        env["bus_root"],
        hostname="workstation",
        email_local="alice.personal",
        os_alias="win",
        privacy_tier="redacted-packet",
    )
    res = delta_sync.sync_deltas(cfg, [src])
    assert res.records_synced == 1
    emitted = _read_gzip_jsonl(res.chunk_paths[0])
    assert emitted[0]["node_id"] == expected_anon
    emitted_text = json.dumps(emitted)
    assert "alice.personal" not in emitted_text
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in emitted_text
    assert "/home/alice" not in emitted_text
    assert "/Users/alice" not in emitted_text


def test_privacy_raw_compact_preserves_internal_allowlist_and_rejects_unknown_tier() -> None:
    record = {
        "node_id": "devbox__alice__linux",
        "session_id": "sess-9",
        "project_slug": "edge-plugin",
        "summary": "Ran pytest locally",
        "cwd": "/home/alice/repo",
    }
    kept = node_privacy.scrub_record(record, privacy_tier="raw-compact")
    assert kept["node_id"] == "devbox__alice__linux"
    assert kept["session_id"] == "sess-9"
    assert kept["project_slug"] == "edge-plugin"
    assert kept["summary"] == "Ran pytest locally"
    assert kept["cwd"] == "/home/alice/repo"

    with pytest.raises(ValueError):
        node_privacy.scrub_text("hello", privacy_tier="invalid-tier")
    with pytest.raises(ValueError):
        node_privacy.scrub_record(record, privacy_tier="invalid-tier")


def test_context_diff_registry_lf_sha256_flags_stale_and_conflict_without_mutating_ssot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]
    transport = node_bus.LocalBusTransport(bus_root)

    ssot_dir = bus_root / "shared-distilled" / "domains" / "payments"
    ssot_dir.mkdir(parents=True, exist_ok=True)
    ssot_file = ssot_dir / "CONTEXT.md"

    ssot_v1_crlf = "# Payments\r\nInvariant: idempotent ledger\r\n"
    ssot_v1_lf = "# Payments\nInvariant: idempotent ledger\n"
    expected_v1_sha = hashlib.sha256(ssot_v1_lf.encode("utf-8")).hexdigest()

    assert node_bus.compute_lf_sha256(ssot_v1_crlf) == expected_v1_sha
    assert node_bus.compute_lf_sha256(ssot_v1_lf) == expected_v1_sha

    ssot_file.write_bytes(ssot_v1_crlf.encode("utf-8"))
    ssot_original_bytes = ssot_file.read_bytes()

    node_a = "laptop__alice__win"
    node_b = "desktop__bob__mac"

    diff_a_path = node_bus.write_context_diff(
        transport, node_a, "payments", ssot_v1_crlf, "+ Add retry cap"
    )
    assert diff_a_path.is_file()
    stored_a = json.loads(diff_a_path.read_text(encoding="utf-8"))
    assert set(stored_a.keys()) == {"base_sha", "domain", "observed_diff"}
    assert stored_a["base_sha"] == expected_v1_sha
    assert stored_a["domain"] == "payments"
    assert stored_a["observed_diff"] == "+ Add retry cap"

    # Single up-to-date node (checked against LF bytes) -> CURRENT
    status_current = node_bus.detect_context_status(transport, "payments", ssot_v1_lf)
    assert status_current.status == node_bus.CONTEXT_STATUS_CURRENT
    assert status_current.stale_nodes == []
    assert status_current.divergent_nodes == []

    # SSOT advances to v2 -> node_a is behind -> STALE_CONTEXT
    ssot_v2 = "# Payments\nInvariant: idempotent ledger\nRule: refund window 30d\n"
    status_stale = node_bus.detect_context_status(transport, "payments", ssot_v2)
    assert status_stale.status == node_bus.CONTEXT_STATUS_STALE
    assert node_a in status_stale.stale_nodes

    # Two nodes on same SSOT with diverging diffs -> CONTEXT_CONFLICT
    node_bus.write_context_diff(transport, node_a, "payments", ssot_v2, "+ Rule A: cap 5")
    node_bus.write_context_diff(transport, node_b, "payments", ssot_v2, "+ Rule B: cap 10")
    status_conflict = node_bus.detect_context_status(transport, "payments", ssot_v2)
    assert status_conflict.status == node_bus.CONTEXT_STATUS_CONFLICT
    assert set(status_conflict.divergent_nodes) >= {node_a, node_b}

    # SSOT file on bus MUST NEVER be overwritten by diff registry writes or status checks
    assert ssot_file.read_bytes() == ssot_original_bytes


def test_top_level_edge_cli_routes_node_and_doctor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env = _isolate_node_env(monkeypatch, tmp_path)
    bus_root = env["bus_root"]

    # Route `edge doctor --json` -> tools.doctor.cli.main(["--json"])
    doctor_calls: List[List[str]] = []

    def _fake_doctor_main(argv: Any = None) -> int:
        doctor_calls.append(list(argv or []))
        return 0

    monkeypatch.setattr(doctor_cli, "main", _fake_doctor_main)
    assert root_cli.main(["doctor", "--json"]) == 0
    assert doctor_calls == [["--json"]]

    # Route `edge node init` & `edge node sync` end-to-end through tools.cli.main
    rc_init = root_cli.main(
        [
            "node",
            "init",
            "--hostname",
            "devbox",
            "--email-local",
            "alice",
            "--bus-root",
            str(bus_root),
            "--os-mode",
            "linux",
            "--brain-dir",
            str(env["brain_dir"]),
        ]
    )
    assert rc_init == 0
    assert (env["edge_home"] / "node.json").is_file()

    src = tmp_path / "cli_events.jsonl"
    src.write_text(json.dumps({"session_id": "s-cli", "seq": 1}) + "\n", encoding="utf-8")

    rc_sync1 = root_cli.main(["node", "sync", "--source", str(src)])
    assert rc_sync1 == 0
    gz_files = list((bus_root / "nodes").rglob("*.jsonl.gz"))
    assert len(gz_files) == 1

    # Re-run `edge node sync` with no new lines -> idempotent, 0 new files
    rc_sync2 = root_cli.main(["node", "sync", "--source", str(src)])
    assert rc_sync2 == 0
    assert len(list((bus_root / "nodes").rglob("*.jsonl.gz"))) == 1

    # Unknown subcommand or empty argv returns deterministic non-zero exit code
    assert root_cli.main([]) != 0
    assert root_cli.main(["not-a-subcommand"]) != 0


def test_slice1_packaging_wrappers_cc_budget_and_stdlib_only() -> None:
    # Verify pyproject.toml declares `edge = "tools.cli:main"` and Python >= 3.11
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'edge = "tools.cli:main"' in pyproject_text
    assert 'requires-python = ">=3.11"' in pyproject_text

    # Verify cross-OS thin wrappers exist for `edge`
    unix_wrapper = REPO_ROOT / "bin" / "edge"
    win_wrapper = REPO_ROOT / "bin" / "edge.cmd"
    assert unix_wrapper.is_file()
    assert win_wrapper.is_file()
    assert "tools.cli" in unix_wrapper.read_text(encoding="utf-8")
    assert "tools.cli" in win_wrapper.read_text(encoding="utf-8")

    # Verify CC <= 10 and stdlib-only imports across all Slice 1 production modules
    slice1_files = [
        REPO_ROOT / "tools" / "cli.py",
        REPO_ROOT / "tools" / "node" / "__init__.py",
        REPO_ROOT / "tools" / "node" / "config.py",
        REPO_ROOT / "tools" / "node" / "privacy.py",
        REPO_ROOT / "tools" / "node" / "bus.py",
        REPO_ROOT / "tools" / "node" / "delta_sync.py",
        REPO_ROOT / "tools" / "node" / "cli.py",
    ]
    stdlib_names = sys.stdlib_module_names
    for path in slice1_files:
        src = path.read_text(encoding="utf-8")
        cc_res = gate_cc.compute_py_fallback_max_cc(src)
        assert cc_res is not None, f"Failed to parse {path}"
        max_cc, fn_name = cc_res
        assert max_cc <= 10, f"{path.name}:{fn_name} has CC={max_cc} > 10"

        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names or top == "tools", f"Non-stdlib import {top} in {path}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in stdlib_names or top == "tools", f"Non-stdlib import {top} in {path}"
