"""``python -m clio_research`` is the same as the ``clio-research`` command."""

import sys

from clio_research.cli import main

sys.exit(main())
