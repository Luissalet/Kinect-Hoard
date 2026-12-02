"""Use the published copilot with the installed family library."""

import hoard_link

# Resolve shared dependencies such as config from the installed package.
__path__.extend(hoard_link.__path__)
