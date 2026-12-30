"""Elektrik kesintisi benzetimi: dosya sistemindeki her değişiklik adımından sonra iş kesilir, bundan sonra hiçbir şey
yazılamaz ve diske işlenmemiş (fsync) dosyalar yarım kalır."""
import builtins
import contextlib
import hashlib
import io
import os
from pathlib import Path


class Cut(BaseException):
    """Elektrik kesildi."""


class _File:
    def __init__(self, disk, handle, path):
        self._disk, self._handle, self._path = disk, handle, path

    def write(self, data):
        self._disk.alive()
        self._disk.unsynced.add(self._path)
        if self._disk.last_step():
            self._handle.write(data[:len(data) // 2])
            self._handle.flush()
            self._disk.cut()
        return self._handle.write(data)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._handle.close()

    def __iter__(self):
        return iter(self._handle)

    def __getattr__(self, name):
        return getattr(self._handle, name)


class Disk:
    def __init__(self, cut_at=None):
        self.cut_at, self.steps, self.dead = cut_at, 0, False
        self.unsynced, self.handles = set(), {}

    def alive(self):
        if self.dead:
            raise Cut()

    def last_step(self):
        self.steps += 1
        return self.cut_at is not None and self.steps >= self.cut_at

    def cut(self):
        self.dead = True
        raise Cut()

    def damage(self):
        """Diske işlenmemiş dosyaların yarısı kaybolur."""
        for path in self.unsynced:
            if os.path.isfile(path):
                with open(path, "r+b") as handle:
                    handle.truncate(os.path.getsize(path) // 2)


@contextlib.contextmanager
def disk(cut_at=None):
    """cut_at: kaçıncı değişiklikten sonra kesileceği (None: kesilmez, yalnızca adımlar sayılır)."""
    state = Disk(cut_at)
    real = {name: getattr(os, name) for name in ("replace", "rename", "link", "unlink", "remove", "mkdir", "rmdir", "fsync")}
    real_open = builtins.open

    def key(path):
        return os.path.normcase(os.path.abspath(os.fspath(path)))

    def step(name):
        def run(path, *args, **kw):
            state.alive()
            result = real[name](path, *args, **kw)
            if name in ("replace", "rename"):
                old, new = key(path), key(args[0])
                state.unsynced = {new + p[len(old):] if p == old or p.startswith(old + os.sep) else p
                                  for p in state.unsynced if p != new}
            elif name in ("unlink", "remove"):
                state.unsynced.discard(key(path))
            if state.last_step():
                state.cut()
            return result
        return run

    def fsync(fd):
        state.alive()
        real["fsync"](fd)
        state.unsynced.discard(state.handles.get(fd))

    def opener(file, mode="r", *args, **kw):
        if isinstance(file, int) or not set(mode) & set("wax+"):
            return real_open(file, mode, *args, **kw)
        state.alive()
        handle = real_open(file, mode, *args, **kw)
        state.handles[handle.fileno()] = key(file)
        if "+" not in mode and state.last_step():
            state.unsynced.add(key(file))
            handle.close()
            state.cut()
        return _File(state, handle, key(file))

    for name in real:
        setattr(os, name, fsync if name == "fsync" else step(name))
    builtins.open = io.open = opener
    try:
        yield state
    finally:
        builtins.open = io.open = real_open
        for name, function in real.items():
            setattr(os, name, function)
        if state.dead:
            state.damage()


def tree(root, ignore=()):
    """{yol: içerik özeti}; klasörler de sayılır. ignore: yolun başlangıcı."""
    root = Path(root)
    found = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if not rel.startswith(tuple(ignore)):
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "klasör"
    return found
