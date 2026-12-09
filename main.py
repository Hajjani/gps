"""GPS: General Problem Solver — web GUI entry point."""
from __future__ import annotations

import sys

from server import app


def main() -> None:
    print("GPS: General Problem Solver — web GUI")
    print("Open: http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nShutting down GPS.")
        sys.exit(0)
