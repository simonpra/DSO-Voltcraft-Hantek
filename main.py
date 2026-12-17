"""Application entry point for the DSO-VOLTCRAFT oscilloscope viewer."""

from __future__ import annotations

import argparse
import logging

from src.gui.app import ScopeApp


def parse_args() -> argparse.Namespace:
    """Parse command-line options."""
    parser = argparse.ArgumentParser(description="Hantek IDSO1070 / Voltcraft DSO Viewer")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug-level logging output.",
    )
    parser.add_argument(
        "--sim",
        action="store_true",
        help="Start in waveform simulator mode without physical oscilloscope hardware.",
    )
    parser.add_argument(
        "--wifi",
        nargs="?",
        const="",
        default=None,
        metavar="HOST[:PORT]",
        help="Start in WiFi TCP mode (default) with an optional target host[:port].",
    )
    return parser.parse_args()


def main() -> None:
    """Configure logging and launch the Tkinter application."""
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    mode = "sim" if args.sim else "wifi"
    wifi_endpoint = args.wifi if args.wifi else None
    app = ScopeApp(sim_mode=args.sim, mode=mode, wifi_endpoint=wifi_endpoint)
    app.mainloop()


if __name__ == "__main__":
    main()
