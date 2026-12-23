"""VORO: the Verified Opportunity and Risk Orchestrator (WP-10).

VORO takes a candidate from a strategy, bot or signal and answers one question with
deterministic rules: after every cost, and allowing for how uncertain the forecast is, is
there enough edge left to propose this to risk? If not, or if anything it needs is missing,
it declines and records why. It proposes; it never approves and never reaches an order.
"""
