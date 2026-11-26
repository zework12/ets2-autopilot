"""Чтение .scs-архивов игры (HashFS v2) и наложение нескольких архивов друг на друга."""

from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from .cityhash import city64

# типы записей метаданных
_IMG, _SAMPLE, _PMA, _PMG = 1, 2, 5, 6
_PLAIN, _DIRECTORY, _MIP_TAIL = 0x80, 0x81, 0x84

_HEADER = struct.Struct("<4shh4sIIIIQQQB")
_ENTRY = struct.Struct("<QIHBB")


@dataclass(slots=True)
class _Entry:
    offset: int
    csize: int
    size: int
    compression: int
    is_dir: bool


class HashFsArchive:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._f = open(self.path, "rb")
        h = _HEADER.unpack(self._f.read(_HEADER.size))
        magic, version, _salt, method, n, ecsize, msize, mcsize, eoff, moff = h[:10]
        if magic != b"SCS#" or method != b"CITY" or version != 2:
            raise ValueError(f"{self.path.name}: не HashFS v2 (версия {version})")

        entries = self._read_raw(eoff, ecsize, _ENTRY.size * n)
        meta = self._read_raw(moff, mcsize, msize)
        self._entries: dict[int, _Entry] = {}
        for i in range(n):
            hsh, midx, mcount, flags, _ = _ENTRY.unpack_from(entries, i * _ENTRY.size)
            plain = None
            for k in range(mcount):
                (packed,) = struct.unpack_from("<I", meta, 4 * (midx + k))
                index, mtype = packed & 0xFFFFFF, packed >> 24
                if mtype in (_PLAIN, _DIRECTORY, _MIP_TAIL):
                    c, s, _u, o = struct.unpack_from("<IIII", meta, 4 * index)
                    plain = _Entry(o * 16, c & 0x0FFFFFFF, s & 0x0FFFFFFF,
                                   c >> 28, bool(flags & 1))
            if plain is not None:
                self._entries[hsh] = plain

    def _read_raw(self, offset: int, csize: int, size: int) -> bytes:
        self._f.seek(offset)
        data = self._f.read(csize)
        return zlib.decompress(data) if csize != size else data

    def _get(self, path: str) -> _Entry | None:
        return self._entries.get(city64(path.strip("/")))

    def read(self, path: str) -> bytes | None:
        e = self._get(path)
        if e is None or e.is_dir:
            return None
        self._f.seek(e.offset)
        raw = self._f.read(e.csize)
        if e.compression == 0:
            return raw
        if e.compression == 1:
            return zlib.decompress(raw)
        if e.compression == 2:
            return zlib.decompress(raw, -15)
        raise NotImplementedError(f"сжатие {e.compression} ({path}) не поддерживается")

    def listdir(self, path: str) -> tuple[list[str], list[str]] | None:
        e = self._get(path)
        if e is None or not e.is_dir:
            return None
        self._f.seek(e.offset)
        raw = self._f.read(e.csize)
        if e.compression == 1:
            raw = zlib.decompress(raw)
        (count,) = struct.unpack_from("<I", raw, 0)
        lengths = raw[4:4 + count]
        pos = 4 + count
        dirs, files = [], []
        for ln in lengths:
            name = raw[pos:pos + ln].decode("utf-8", "replace")
            pos += ln
            (dirs.append(name[1:]) if name.startswith("/") else files.append(name))
        return dirs, files

    def close(self):
        self._f.close()


class GameFs:
    """Файловая система игры: архивы накладываются, более поздний перекрывает ранний."""

    def __init__(self, game_dir: str | os.PathLike, names: list[str] | None = None):
        self.game_dir = Path(game_dir)
        if names is None:
            names = sorted(p.name for p in self.game_dir.glob("*.scs"))
        self.archives: list[HashFsArchive] = []
        for name in names:
            try:
                self.archives.append(HashFsArchive(self.game_dir / name))
            except (ValueError, OSError) as exc:
                print(f"[gamefs] пропускаю {name}: {exc}")

    def read(self, path: str) -> bytes | None:
        for a in reversed(self.archives):
            data = a.read(path)
            if data is not None:
                return data
        return None

    def listdir(self, path: str) -> tuple[list[str], list[str]]:
        dirs: set[str] = set()
        files: set[str] = set()
        for a in self.archives:
            r = a.listdir(path)
            if r:
                dirs.update(r[0])
                files.update(r[1])
        return sorted(dirs), sorted(files)
