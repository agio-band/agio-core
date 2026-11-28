import json
import traceback

from agio.tools import custom_pipe


def write_error_to_pipe(error: Exception):
    """
    Last-resort error reporting through the custom pipe.

    Covers failures that happen outside the command callback
    (plugin loading, cli setup, import errors): the command-level
    handler in base_command writes the error itself and marks the
    exception with __agio_pipe_reported__, so it is not sent twice.
    The pipe must carry only json in any case
    """
    if getattr(error, '__agio_pipe_reported__', False):
        return
    if not custom_pipe.pipe_defined():
        return
    payload = {
        'error': {
            'type': type(error).__name__,
            'message': str(error),
            'traceback': traceback.format_exc(),
        }
    }
    try:
        custom_pipe.write_pipe(json.dumps(payload).encode('utf-8'))
    except OSError:
        pass  # the traceback is already going to the console


def main():
    try:
        # import inside main(): importing agio.core initializes and loads
        # plugins, which may fail - this failure must also be reported
        # to the custom pipe, so it must happen inside the try block
        from agio.core.cli.setup_commands import agio_group
        agio_group()
    except Exception as error:
        write_error_to_pipe(error)
        raise


if __name__ == '__main__':
    main()
