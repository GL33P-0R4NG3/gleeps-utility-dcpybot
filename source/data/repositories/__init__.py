"""Feature-specific database operations sharing one connection policy."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

import aiosqlite


@dataclass
class Repository:
    """Open a fresh, foreign-key-enabled connection for each operation."""

    connect: Callable[[], AbstractAsyncContextManager[aiosqlite.Connection]]
