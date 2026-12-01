"""RefundGuard agent: reads a ticket, gathers evidence through MCP tools, proposes an action.

The agent never moves money. Its only output is a Proposal, which the policy layer and a human check.
"""

from refundguard_agent.schema import Proposal

__all__ = ["Proposal"]
