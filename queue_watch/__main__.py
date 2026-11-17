"""Allow `python -m queue_watch`."""
import sys

from queue_watch.cli import main

if __name__ == "__main__":
    sys.exit(main())
