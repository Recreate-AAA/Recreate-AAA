from pathlib import PurePosixPath, PureWindowsPath

from bench_builder.program_bench import _host_io_path
from bench_builder.util.paths import same_location, without_extended_prefix


def test_extended_length_spelling_names_the_same_location():
    plain = PureWindowsPath("C:\\runs\\task\\run\\interactive\\play-1\\runtime")
    share = PureWindowsPath("\\\\host\\share\\runs\\play-1\\runtime")

    assert same_location(PureWindowsPath("\\\\?\\" + str(plain)), plain)
    assert same_location(plain, PureWindowsPath("\\\\?\\c:\\RUNS\\task\\run\\interactive\\play-1\\runtime"))
    assert same_location(PureWindowsPath("\\\\?\\UNC\\host\\share\\runs\\play-1\\runtime"), share)
    assert without_extended_prefix(PureWindowsPath("\\\\?\\unc\\host\\share\\runs")) == PureWindowsPath(
        "\\\\host\\share\\runs"
    )
    assert not same_location(PureWindowsPath("\\\\?\\C:\\runs\\task\\other\\runtime"), plain)
    assert not same_location(PureWindowsPath("\\\\?\\UNC\\host\\other\\runs\\play-1\\runtime"), share)


def test_a_posix_path_is_compared_as_it_is():
    odd = PurePosixPath("\\\\?\\C:\\runs")

    assert without_extended_prefix(odd) is odd
    assert not same_location(odd, PurePosixPath("C:\\runs"))


def test_a_resolved_folder_equals_its_resolved_host_io_spelling(tmp_path):
    folder = tmp_path / "interactive" / "play-1" / "runtime"
    folder.mkdir(parents=True)

    assert same_location(_host_io_path(folder).resolve(), folder.resolve())
    assert same_location(_host_io_path(folder).resolve(strict=True), (folder.parent / "stop.json").resolve().parent / "runtime")
