"""The ``finhub`` command.

Its own module so the command line is parsed before ``FinHub.main`` is
imported: importing it reads the settings, creates the data directories and
opens the database, none of which ``--help`` or a bad option should do.
"""
import argparse


def build_parser() -> argparse.ArgumentParser:
    import cjtrade
    parser = argparse.ArgumentParser(prog="finhub",
                                     description="Serve the FinHub web UI on 127.0.0.1.")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {cjtrade.__version__}")
    parser.add_argument("--port", type=int, default=8000, help="Port on 127.0.0.1 (default 8000).")
    parser.add_argument("--reload", action="store_true",
                        help="Restart when the code changes (development).")
    return parser


def cli(argv=None) -> None:
    """Serve the UI on 127.0.0.1.

    Loopback only, with no option to widen it. The pages are behind FinHub's
    login, but the engine and broker it drives are not authenticated at all;
    to reach FinHub from another machine, forward the port over SSH
    (``ssh -L 8000:127.0.0.1:8000 host``).
    """
    args = build_parser().parse_args(argv)

    import uvicorn
    from cjtrade.apps.FinHub import main
    from cjtrade.pkgs.logger import setup_logging
    setup_logging()
    main.log.info("FinHub on http://127.0.0.1:%d", args.port)
    uvicorn.run("cjtrade.apps.FinHub.main:app" if args.reload else main.app,
                host="127.0.0.1", port=args.port, reload=args.reload, log_config=None)


if __name__ == "__main__":
    cli()
