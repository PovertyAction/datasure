"""
Command-line interface for DataSure.

This module provides the main entry point for running DataSure
as a command-line application.
"""

import argparse
import logging
import sys
from pathlib import Path

import streamlit.web.cli as stcli

from datasure.cli_commands import (
    OVERVIEW,
    PURPOSE,
    CommandParser,
    add_commands,
    port_number,
    run_command,
)
from datasure.utils.app_server import DEFAULT_PORT, register_app


class _SuppressStaticSyncRouteError(logging.Filter):
    """Suppress spurious WinError 123 from Streamlit's static/:sync: routing on Windows.

    Streamlit's internal /:sync: endpoint is sometimes misrouted to the static
    file handler, which constructs an invalid Windows path containing ':sync:'.
    """

    def filter(self, record):
        if record.exc_info:
            exc = record.exc_info[1]
            if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 123:
                filename = str(getattr(exc, "filename", "") or "")
                if ":sync:" in filename:
                    return False
        return True


def main():
    """Main CLI entry point for DataSure."""
    parser = CommandParser(
        description=PURPOSE,
        epilog=OVERVIEW,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.set_defaults(command=None)

    parser.add_argument(
        "--host",
        help="Host to bind the server to (default: localhost)",
    )

    parser.add_argument(
        "--port",
        dest="top_port",
        metavar="PORT",
        type=port_number,
        help="Port to bind the server to (default: 8501)",
    )

    parser.add_argument(
        "--logging",
        type=str,
        help="Level of logging for Streamlit's internal logger: 'error', 'warning', 'info', or 'debug'. (default: info)",
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"DataSure {get_version()}",
    )

    parser.add_argument(
        "-p",
        "--project",
        dest="top_project",
        metavar="NAME",
        help="Project the command works on, by name or ID",
    )

    add_commands(parser)
    args = parser.parse_args()

    if args.command is not None:
        _merge_top_options(parser, args)
        sys.exit(run_command(args))
    if args.top_project is not None:
        parser.error("-p needs a command, for example: datasure -p NAME open")

    host = args.host or "localhost"
    port = args.top_port or DEFAULT_PORT
    log_level = args.logging or "info"

    # Find the app.py file in the package
    app_path = Path(__file__).parent / "app.py"

    if not app_path.exists():
        print(f"Error: Could not find app.py at {app_path}", file=sys.stderr)
        print("Make sure the package is installed properly.", file=sys.stderr)
        sys.exit(1)

    # Launch Streamlit with the app.py file
    browser_address = "localhost" if host == "0.0.0.0" else host

    sys.argv = [
        "streamlit",
        "run",
        str(app_path),
        "--server.address",
        host,
        "--server.port",
        str(port),
        "--browser.serverAddress",
        browser_address,
        "--browser.serverPort",
        str(port),
        "--browser.gatherUsageStats",
        "false",
        "--logger.level",
        str(log_level),
    ]

    logging.getLogger("uvicorn.error").addFilter(_SuppressStaticSyncRouteError())

    register_app(host, port)

    sys.exit(stcli.main())


def _merge_top_options(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Apply -p and --port typed before the command; stop on any other option.

    An option that would have no effect, or two that disagree, is an error.
    """
    name = " ".join(args.command.path)
    for option in ("host", "logging"):
        if getattr(args, option) is not None:
            parser.error(f"--{option} only applies when starting the app")
    for option, early in (("project", args.top_project), ("port", args.top_port)):
        if early is not None:
            if not hasattr(args, option):
                parser.error(f"--{option} doesn't apply to '{name}'")
            if getattr(args, option) not in (None, early):
                parser.error(f"--{option} was given twice, with different values")
            setattr(args, option, early)
    if getattr(args, "project", None) is not None and not args.project.strip():
        parser.error("-p is empty; give it a project name")


def get_version():
    """Get the package version."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("DataSure")
    except PackageNotFoundError:
        # Better to admit ignorance than report a stale hardcoded version
        return "unknown"


if __name__ == "__main__":
    main()
