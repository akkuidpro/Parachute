"""Entry point for Parachute.exe (built with PyInstaller, no console window)."""

import sys

from parachute.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
