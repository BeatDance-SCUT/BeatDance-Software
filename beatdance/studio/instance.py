"""Only one Studio process may mutate an application data directory."""

from pathlib import Path
import os


class InstanceLock:
    def __init__(self, home):
        path = Path(home)
        path.mkdir(parents=True, exist_ok=True)
        self.file = (path / "studio.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.file.close()
            raise ValueError("此数据目录已由另一个 BeatDance Studio 实例打开。") from error

    def close(self):
        self.file.close()
