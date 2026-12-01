"""Tax-fetch agent: logs in to the TaxDesk (mock) portal and fetches AIS / filed ITRs.

Playwright drives the fixed steps. Claude is asked only when the agent lands on
a screen it does not recognise, and it only ever sees redacted page text.

Phase 4: login and navigation to the AIS page.
"""

from .agent import TaxPortalAgent
from .config import AgentConfig, Credentials
from .errors import AgentStopped

__all__ = ["AgentConfig", "AgentStopped", "Credentials", "TaxPortalAgent"]
