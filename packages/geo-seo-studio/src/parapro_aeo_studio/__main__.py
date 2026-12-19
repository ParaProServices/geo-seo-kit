import sys
import os

# Both imports above are built in or frozen on the supported CPython builds.
_cwd = os.path.normcase(os.path.abspath(os.getcwd()))
sys.path[:] = [path for path in sys.path if path and os.path.normcase(os.path.abspath(path)) != _cwd]

from .cli import main  # noqa: E402

raise SystemExit(main())
