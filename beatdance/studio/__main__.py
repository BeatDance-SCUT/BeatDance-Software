"""Local HTTP API and same-origin WebSocket for BeatDance Studio."""

import argparse
from pathlib import Path
from sqlite3 import Error as DatabaseError
from zipfile import BadZipFile

from ..paths import PROJECT_ROOT
from .instance import InstanceLock
from .library import backup_library, stage_library
from .live import RECOVERY_SECONDS
from .server import StudioServer, WEB


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--setup-admin", action="store_true", help="print a one-time admin setup code")
    mode.add_argument("--backup-library", type=Path, metavar="ZIP", help="back up all accounts with Studio stopped")
    mode.add_argument("--restore-library", type=Path, metavar="ZIP", help="stage an offline full-library restore")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="workspace containing data/recordings")
    parser.add_argument("--home", type=Path, help="directory for the local Studio database")
    parser.add_argument("--recovery-seconds", type=float, default=RECOVERY_SECONDS)
    args = parser.parse_args()
    if not 1 <= args.recovery_seconds <= 300:
        parser.error("--recovery-seconds must be between 1 and 300")
    if not (args.backup_library or args.restore_library) and not (WEB / "dist" / "studio.js").is_file():
        parser.exit(1, "Build the frontend first: npm --prefix beatdance/studio/web ci "
                       "and npm --prefix beatdance/studio/web run build\n")
    try:
        if args.restore_library:
            home = Path(args.home or args.root / "data" / "studio").resolve()
            instance = InstanceLock(home)
            try:
                print(stage_library(home, args.root.resolve() / "data" / "recordings", args.restore_library))
            finally:
                instance.close()
            return
        with StudioServer(0 if args.backup_library else args.port, args.root, home=args.home,
                          recovery_seconds=args.recovery_seconds) as server:
            if args.backup_library:
                if args.backup_library.suffix.lower() != ".zip" or args.backup_library.exists():
                    raise ValueError("请选择尚不存在的 ZIP 文件作为全库备份。")
                backup_library(server, args.backup_library.resolve())
                print(args.backup_library.resolve())
                return
            url = f"http://127.0.0.1:{server.server_port}"
            if args.setup_admin:
                print(f"Admin setup code: {server.accounts.setup_code()}", flush=True)
            print(f"BeatDance Studio  {url}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (ValueError, OSError, DatabaseError, KeyError, BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
