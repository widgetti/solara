"""The guard: one function of the app that decides who gets a page and a kernel (see `guard`)."""

import typing
from typing import Awaitable, Callable, Optional, Union

if typing.TYPE_CHECKING:
    # only for type checking: a Flask-only install does not have starlette
    from starlette.requests import HTTPConnection
    from starlette.responses import Response
    from typing_extensions import Literal

    GuardResult = Union[Literal[True], Response]
    Guard = Callable[[HTTPConnection], Union[GuardResult, Awaitable[GuardResult]]]

current: Optional["Guard"] = None


def guard(f: "Guard") -> "Guard":
    """Decorator for the function that decides who may use the app.

    Solara calls it with the request before it serves a page, and with the websocket before it accepts it.
    Return `True` to allow it. Return a Starlette response (e.g. a login page or a redirect) to refuse it: the
    browser gets that response instead of the page, and a websocket is refused, so no kernel starts.
    With a `JSONResponse`, the browser gets the solara page, which shows the json using `templates/guard.html`.
    When the function raises or returns anything else, the browser gets a 503.

    The function can be sync (it runs in a worker thread) or async. There is one guard: the last one wins.
    """
    global current
    from . import kernel_context

    # A script with a widget as page runs again for every page. Its new guard would refer to the variables of
    # that one page, so we keep the guard of when the app started (the context of that is not in contexts).
    context = kernel_context._get_current_context_or_none()
    if current is not None and context is not None and kernel_context.contexts.get(context.id) is context:
        return f
    current = f
    return f
