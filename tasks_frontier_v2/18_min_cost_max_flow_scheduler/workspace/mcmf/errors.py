class MCMFError(Exception):
    """Base error for min-cost max-flow and scheduling."""


class InvalidGraphError(MCMFError):
    """Raised on malformed network or incompatible constraint definitions."""


class NegativeCycleError(MCMFError):
    """Raised when a negative-cost cycle is detected in a positive-capacity residual graph."""


class InfeasibleCirculationError(MCMFError):
    """Raised when no feasible circulation satisfies lower/upper bounds and node demands."""


class InfeasibleScheduleError(MCMFError):
    """Raised when scheduling constraints (e.g., precedence DAG) are inconsistent or infeasible."""
