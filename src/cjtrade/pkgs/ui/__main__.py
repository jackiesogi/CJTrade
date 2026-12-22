"""
Allow ``python -m cjtrade.pkgs.ui <form.toml> [--renderer=<name>]`` to be used
as the eval source in shell scripts:

    eval "$(uv run python -m cjtrade.pkgs.ui myform.toml --renderer=web "$@")"
"""
import argparse
import sys

from .engine import FormEngine


def main() -> None:
    """Parse ``config`` and ``--renderer``, run the form and print export lines.

    Warnings
    --------
    Runs FormEngine.run, so it persists answers to the state dir; the web
    renderer starts a local server and opens a browser.
    """
    parser = argparse.ArgumentParser(
        prog="python -m cjtrade.pkgs.ui",
        description="Run a FormEngine and print shell export lines.",
    )
    parser.add_argument("config", help="Path to the .toml form definition")
    parser.add_argument("--renderer", default="auto", help="Renderer: auto / web / cli / legacy-cli / zenity")
    # parse_known_args: field flags such as --mode are read by FormEngine
    # from sys.argv, so they must not be rejected here.
    args, _ = parser.parse_known_args()

    engine = FormEngine(args.config, renderer=args.renderer)
    engine.print_exports(engine.run())


if __name__ == "__main__":
    main()
