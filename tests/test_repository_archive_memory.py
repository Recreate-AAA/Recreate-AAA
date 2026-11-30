"""Git imports retain exact files without buffering the archive on the heap."""

import io
import subprocess
import tarfile

import pytest

from bench_builder import program_bench as pb


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "core.autocrlf", "false"], check=True)
    contents = {"index.html": b"<canvas>game</canvas>\n", "assets/数据.bin": bytes(range(256)) * 1025,
                "empty.txt": b""}
    for name, data in contents.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture"], check=True)
    return root, contents


def test_git_import_preserves_files_without_capturing_archive_bytes(repository, tmp_path, monkeypatch):
    root, contents = repository
    original = pb.subprocess.run
    archive_results = []

    def run(command, **options):
        if command[:2] == ["git", "archive"]:
            assert hasattr(options["stdout"], "fileno")
            result = original(command, **options)
            assert result.stdout is None
            archive_results.append(result)
            return result
        return original(command, **options)

    monkeypatch.setattr(pb.subprocess, "run", run)
    target = tmp_path / "extracted"
    pb._extract_commit(root, "HEAD", target)
    assert {path.relative_to(target).as_posix(): path.read_bytes()
            for path in target.rglob("*") if path.is_file()} == contents
    assert len(archive_results) == 1


def test_git_failure_does_not_create_or_modify_target(repository, tmp_path):
    root, _ = repository
    for existing in (False, True):
        target = tmp_path / str(existing)
        if existing:
            target.mkdir()
            (target / "keep.txt").write_bytes(b"untouched")
        with pytest.raises(pb.ProgramBenchError, match="git command failed"):
            pb._extract_commit(root, "missing-ref", target)
        assert target.exists() is existing
        if existing:
            assert list(target.iterdir()) == [target / "keep.txt"]
            assert (target / "keep.txt").read_bytes() == b"untouched"


@pytest.mark.parametrize("name", ["../escape", "/absolute"])
def test_disk_backed_archive_keeps_path_validation(tmp_path, monkeypatch, name):
    def archive(_args, *, cwd, text, stdout):
        with tarfile.open(fileobj=stdout, mode="w:") as handle:
            member = tarfile.TarInfo(name)
            member.size = 4
            handle.addfile(member, io.BytesIO(b"data"))
        return subprocess.CompletedProcess([], 0)

    monkeypatch.setattr(pb, "_git", archive)
    with pytest.raises(pb.ProgramBenchError, match="unsafe path"):
        pb._extract_commit(tmp_path, "HEAD", tmp_path / "extracted")
    assert not (tmp_path / "escape").exists()
