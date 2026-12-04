import hashlib
import json
import socket
from pathlib import Path

import pytest


def write_jsonl(path: Path, rows, newline="\n") -> str:
    data = "".join(json.dumps(r, ensure_ascii=False) + newline for r in rows).encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def write_report(path: Path, data_file: Path, sha: str, count: int, fmt="kanon-test-report-v1") -> None:
    report = {"format": fmt, "outputs": [{"path": data_file.name, "sha256": sha, "records": count}]}
    path.write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any attempt to open a socket fails the test: the system must stay offline."""
    def guard(*args, **kwargs):
        raise AssertionError("network access attempted")
    monkeypatch.setattr(socket, "socket", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


@pytest.fixture
def dataset(tmp_path):
    """Build a small input set. Call with profile and candidate rows."""
    def build(profiles, candidates, provider=None, provider_report=True, newline="\n"):
        d = tmp_path / "in"
        d.mkdir(exist_ok=True)
        pf = d / "bibliographic-profiles.jsonl"
        cf = d / "fulltext-candidates.jsonl"
        psha = write_jsonl(pf, profiles, newline)
        csha = write_jsonl(cf, candidates, newline)
        write_report(d / "bibliographic-profile-report.json", pf, psha, len(profiles))
        write_report(d / "fulltext-discovery-report.json", cf, csha, len(candidates))
        args = ["--profile-report", str(d / "bibliographic-profile-report.json"),
                "--candidates", str(cf),
                "--discovery-report", str(d / "fulltext-discovery-report.json")]
        if provider:
            for name, rows in provider.items():
                f = d / f"{name}-works.jsonl"
                sha = write_jsonl(f, rows, newline)
                args += ["--provider-metadata", f"{name}={f}"]
                if provider_report:
                    rp = d / f"{name}-run-report.json"
                    write_report(rp, f, sha, len(rows))
                    args += ["--provider-report", str(rp)]
        return d, args
    return build


def read_jsonl(path: Path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
