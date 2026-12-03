"""What the copies of the guard service share (M7-10 step 5): the link to the shared store and
what a copy does while it is down. The store's own adapter is in ``shared.adapters``.

Nothing is imported here: the gateway imports :mod:`guardrail_engine.shared.link`, and
:mod:`guardrail_engine.shared.rate` imports the gateway.
"""
