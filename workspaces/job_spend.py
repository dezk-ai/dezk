"""ADR 0316: the spend limit of a background job, over all its attempts.

An application guard with estimated prices, not a security boundary. The member's and the company's own spend limits
are apart from it. The model calls that already run when the limit is near still finish.
"""
from .errors import ProviderDenied
from .model_prices import round_cost

# The next round's cost is estimated from the newest rounds: the first round of a turn writes the prompt cache.
RECENT_ROUNDS = 3


class JobSpend:
    """What one job spent, read from the durable rounds of its turn.

    ``rates()`` gives the model's current rates, or None for a model with no price, which has no cost to bound. The
    turn's own rounds record their cost. ``side`` adds the cost of the job's other model calls (a delegated child's
    rounds, a summary, an ending check) to the turn's newest recorded round, so a later attempt counts it too.
    """

    def __init__(self, limit, ledger, grant, rates):
        self.limit, self.ledger, self.grant, self.rates = limit, ledger, grant, rates
        self.pending = 0

    def cost(self, usage, cache=None):
        rates = self.rates()
        if rates is None:
            return None
        cache = cache or {}
        return round_cost(rates, usage['input_tokens'], usage['output_tokens'],
                          cache.get('read', 0), cache.get('write', 0))

    def side(self, usage, cache=None):
        cost = self.cost(usage, cache)
        if not cost:
            return
        try:
            recorded = self.ledger.add_side_cost(self.grant, cost)
        except ProviderDenied:
            recorded = False
        if not recorded:
            # No round of the turn has a record yet; the next round's record takes it.
            self.pending += cost

    def total(self, usage=None, cache=None):
        """What the job's turn cost, at its end. ``usage`` and ``cache`` are those of its last round, whose record is
        not settled yet and would count its whole reservation."""
        rates = self.rates()
        costs = self.ledger.turn_costs(
            self.grant, lambda given, made: 0 if rates is None else round_cost(rates, given, made))
        last = None if usage is None else self.cost(usage, cache)
        if costs and last is not None:
            costs[-1] = (last, costs[-1][1])
        return self.pending + sum(own + side for own, side in costs)

    def near(self, rounds):
        """Whether the limit has no room for one more usual round and then ``rounds`` rounds for the answer. Costs
        that cannot be read count as a reached limit."""
        rates = self.rates()
        if rates is None:
            return False
        try:
            costs = self.ledger.turn_costs(self.grant, lambda given, made: round_cost(rates, given, made))
        except ProviderDenied:
            return True
        spent = self.pending + sum(own + side for own, side in costs)
        largest = max((own for own, _ in costs[-RECENT_ROUNDS:]), default=0)
        return spent + 1.5 * largest * (rounds + 1) > self.limit
