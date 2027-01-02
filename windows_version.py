#!/usr/bin/env python3
"""Write the name and version that Windows shows for the app, in the form PyInstaller's --version-file reads.

python3 windows_version.py v1.2.3 FILE. Anything but a version tag, such as a branch name, counts as 0.0.0.
"""
import re
import sys
from pathlib import Path

NAME = "Warcraft Log Comparator"


def version_of(tag):
    found = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    return tuple(map(int, found.groups())) if found else (0, 0, 0)


def version_file(tag):
    version = version_of(tag)
    dotted, numbers = ".".join(map(str, version)), (*version, 0)
    texts = {"ProductName": NAME, "ProductVersion": dotted, "FileDescription": NAME, "FileVersion": dotted,
             "InternalName": "WarcraftLogComparator", "OriginalFilename": "WarcraftLogComparator-Windows.exe",
             "LegalCopyright": "Apache License 2.0"}
    entries = ", ".join(f"StringStruct({name!r}, {value!r})" for name, value in texts.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[\n"
            f"  StringFileInfo([StringTable('040904B0', [{entries}])]),\n"
            f"  VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(version_file(sys.argv[1]), "utf-8")
