"""The Witness emitter the carried hooks call (session kit 55): the real one, with its complaints kept quiet.

The real emitter prints a line on stderr when it cannot write, and Claude Code shows a blocking hook's stderr to
the model as the reason. The runner beside this file names the real one in CARRIED_WITNESS_EMIT. Fail-open: a
missing, broken or unwritable Witness changes nothing the hook says or returns.
"""
import contextlib
import importlib.util
import io
import os


def emit(product, event, **fields):
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec = importlib.util.spec_from_file_location("witness_emit_real", os.environ["CARRIED_WITNESS_EMIT"])
            real = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(real)
            return bool(real.emit(product, event, **fields))
    except (Exception, SystemExit):
        return False
