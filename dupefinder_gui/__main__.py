"""Start the window:  python -m dupefinder_gui"""

import sys
import tkinter as tk

from .window import MainWindow


def main() -> None:
    if sys.platform == "win32":
        # Make text sharp on high-resolution screens instead of blurry.
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
