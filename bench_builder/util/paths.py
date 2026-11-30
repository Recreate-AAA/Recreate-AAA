"""Path comparison across the Windows extended-length spelling of a path."""

from pathlib import PurePath, PureWindowsPath


_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


def without_extended_prefix(path: PurePath) -> PurePath:
    r"""Return ``\\?\C:\x`` as ``C:\x`` and ``\\?\UNC\host\share\x`` as ``\\host\share\x``."""

    if not isinstance(path, PureWindowsPath):
        return path
    value = str(path)
    if value[: len(_EXTENDED_UNC)].upper() == _EXTENDED_UNC:
        return type(path)("\\\\" + value[len(_EXTENDED_UNC):])
    if value.startswith(_EXTENDED):
        return type(path)(value[len(_EXTENDED):])
    return path


def same_location(first: PurePath, second: PurePath) -> bool:
    r"""Whether two already resolved paths name the same place.

    ``Path.resolve()`` keeps a ``\\?\`` prefix, so the prefixed and the plain spelling of
    one folder are unequal when compared directly.
    """

    return without_extended_prefix(first) == without_extended_prefix(second)
