"""Entry point for bin/adlc: runs the validators package without installing it."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Hooks run on every read, edit, and shell command. Importing the full CLI there
# loads every validator. Dispatch the hook before that import.
_args = sys.argv[1:]
if _args[:1] == ["hook"]:
    from adlc.hook import main as _hook_main  # noqa: E402

    sys.exit(_hook_main(_args[1:]))
if _args[:1] == ["cursor-rule"]:
    from adlc.cursor_rule import run as _cursor_rule  # noqa: E402

    sys.exit(_cursor_rule())

from adlc.__main__ import main  # noqa: E402

sys.exit(main())
