import functools
import logging
import os
import pdb
import sys
import threading
import traceback
import warnings
from pathlib import Path
from typing import Any, Dict, MutableMapping, Tuple

import ipykernel.kernelbase
import IPython.display
import ipywidgets
import ipywidgets.widgets.widget_output
from IPython.core.interactiveshell import InteractiveShell

import solara
import solara.util

from . import app, kernel_context, reload, settings, vue_templates
from .utils import pdb_guard

logger = logging.getLogger("solara.server.patch")
try:
    from reacton.patch_display import patch as patch_display
except:  # noqa
    patch_display = None  # type: ignore

if patch_display is not None and sys.platform != "emscripten":
    patch_display()
ipywidget_version_major = int(ipywidgets.__version__.split(".")[0])
ipykernel_version_major = int(ipykernel.__version__.split(".")[0])


class _NoopEvents:
    """Stands in for IPython's EventManager, which the pyplot interface of matplotlib uses.

    A MagicMock did this before, but a MagicMock is a large reference cycle, so every FakeIPython left garbage that
    only the garbage collector could free. This object has no state, so one shared instance is enough.
    """

    def register(self, *args, **kwargs):
        pass

    def unregister(self, *args, **kwargs):
        pass

    def trigger(self, *args, **kwargs):
        pass


_noop_events = _NoopEvents()


class FakeIPython:
    def __init__(self, context: kernel_context.VirtualKernelContext):
        self.context = context
        self.kernel = context.kernel
        self._display_pub: Any = None
        # needed for the pyplot interface of matplotlib
        # (although we don't really support it)
        self.events = _noop_events
        self.user_ns: Dict[Any, Any] = {}
        self.custom_exceptions = ()

    @property
    def display_pub(self):
        if self._display_pub is None:
            self._display_pub = self.kernel.shell.display_pub
        return self._display_pub

    @display_pub.setter
    def display_pub(self, value):
        self._display_pub = value

    def enable_gui(self, gui):
        logger.error("ignoring call to enable_gui(%s)", gui)

    def register_post_execute(self, callback):
        # mpl requires this
        pass

    def set_parent(self, *args):
        pass

    def showtraceback(self):
        if settings.main.use_pdb:
            logger.exception("Exception, will be handled by debugger")
            pdb.post_mortem()
        etype, value, tb = sys.exc_info()
        traceback_string = "".join(traceback.format_exception(etype, value, tb))
        # keep the message short and pass the exception via exc_info: error trackers (e.g. Sentry)
        # group on the log message, so formatting the traceback into it puts every uncaught
        # exception of every app into a single issue.
        logger.error("Uncaught exception", exc_info=value)
        msg = {
            "type": "exception",
            "traceback": traceback_string,
        }

        for socket in self.context.control_sockets:
            try:
                socket.send_json(msg)
            except:  # noqa
                # TODO: should we remove it from the list?
                pass

    def magic(self, *args):
        # proplot requires this
        pass

    def register_magic_function(self, func, magic_kind="line", magic_name=None):
        # IPython's @register_line_magic/@register_cell_magic decorators call this, and some
        # libraries (e.g. mermaid-py) use them at import time. We do not support magics, so we ignore it.
        pass

    def set_custom_exc(self, exc_tuple, handler):
        # make dask work
        pass


Kernel_instance_original = ipykernel.kernelbase.Kernel.instance.__func__  # type: ignore


def kernel_instance_dispatch(cls, *args, **kwargs):
    context = kernel_context._get_current_context_or_none()
    if context is not None:
        return context.kernel
    else:
        return Kernel_instance_original(cls, *args, **kwargs)


Kernel_initialized_initial = ipykernel.kernelbase.Kernel.initialized.__func__  # type: ignore


def kernel_initialized_dispatch(cls):
    if app is None:  # python is shutting down, and the comm dtor wants to send a close message
        return False
    if kernel_context._get_current_context_or_none() is not None:
        return True
    else:
        return Kernel_initialized_initial(cls)


InteractiveShell_instance_initial = InteractiveShell.instance.__func__  # type: ignore


def interactive_shell_instance_dispatch(cls, *args, **kwargs):
    context = kernel_context._get_current_context_or_none()
    if context is not None:
        return context.kernel.shell
    else:
        return InteractiveShell_instance_initial(cls, *args, **kwargs)


def display_solara(
    *objs,
    include=None,
    exclude=None,
    metadata=None,
    transient=None,
    display_id=None,
    raw=False,
    clear=False,
    **kwargs,
):
    print(*objs)  # noqa


# from IPython.core.interactiveshell import InteractiveShell

# if transient is None:
#     transient = {}
# if metadata is None:
#     metadata = {}
# from IPython.core.display_functions import _new_id

# if display_id:
#     if display_id is True:
#         display_id = _new_id()
#     transient["display_id"] = display_id
# if kwargs.get("update") and "display_id" not in transient:
#     raise TypeError("display_id required for update_display")
# if transient:
#     kwargs["transient"] = transient

# if not objs and display_id:
#     # if given no objects, but still a request for a display_id,
#     # we assume the user wants to insert an empty output that
#     # can be updated later
#     objs = [{}]
#     raw = True

# if not raw:
#     format = InteractiveShell.instance().display_formatter.format

# if clear:
#     clear_output(wait=True)

# for obj in objs:
#     if raw:
#         publish_display_data(data=obj, metadata=metadata, **kwargs)
#     else:
#         format_dict, md_dict = format(obj, include=include, exclude=exclude)
#         if not format_dict:
#             # nothing to display (e.g. _ipython_display_ took over)
#             continue
#         if metadata:
#             # kwarg-specified metadata gets precedence
#             _merge(md_dict, metadata)
#         publish_display_data(data=format_dict, metadata=md_dict, **kwargs)
# if display_id:
#     return DisplayHandle(display_id)

get_ipython_original = IPython.get_ipython


def get_ipython():
    context = kernel_context._get_current_context_or_none()
    if context is not None:
        # one per context: get_ipython() is called often, for instance for every widget message
        if context._fake_ipython is None:
            context._fake_ipython = FakeIPython(context)
        return context._fake_ipython
    else:
        return get_ipython_original()


class context_dict(MutableMapping):
    def _get_context_dict(self) -> dict:
        raise NotImplementedError

    def __delitem__(self, key) -> None:
        self._get_context_dict().__delitem__(key)

    def __getitem__(self, key):
        return self._get_context_dict().__getitem__(key)

    def __iter__(self):
        return self._get_context_dict().__iter__()

    def __len__(self):
        return self._get_context_dict().__len__()

    def __setitem__(self, key, value):
        self._get_context_dict().__setitem__(key, value)

    # support OrderedDict API for matplotlib
    def move_to_end(self, key, last=True):
        assert last, "only last=True is supported"
        item = self.pop(key)
        self[key] = item

    # matplotlib assumes .values() returns a list
    def values(self):
        return list(self._get_context_dict().values())


class context_dict_widgets(context_dict):
    def _get_context_dict(self) -> dict:
        context = kernel_context._get_current_context_or_none()
        if context is not None:
            return context.widgets
        else:
            return global_widgets_dict


class context_dict_templates(context_dict):
    def _get_context_dict(self) -> dict:
        context = kernel_context._get_current_context_or_none()
        if context is not None:
            return context.templates
        else:
            return global_templates_dict


class context_dict_user(context_dict):
    def __init__(self, name, default_dict):
        self.name = name
        self.default_dict = default_dict

    def _get_context_dict(self) -> dict:
        context = kernel_context._get_current_context_or_none()
        if context is not None:
            if self.name not in context.user_dicts:
                context.user_dicts[self.name] = {}
            return context.user_dicts[self.name]
        else:
            return self.default_dict


def _update_templates(path: Path):
    logger.info("Vue file changed: %s", path)
    template_content = path.read_text(encoding="utf-8")
    abs_path = os.path.abspath(str(path))
    for context in list(kernel_context.contexts.values()):
        with context.lock, context:
            for filepath, widget in list(context.templates.items()):
                if isinstance(filepath, str) and filepath.startswith("solara-style://"):
                    continue
                if reload._normalize(filepath) == reload._normalize(path):
                    vue_templates.update_template(widget, template_content, source_path=abs_path)


@functools.lru_cache(maxsize=1024)
def _read_text_cached(abs_path: str) -> str:
    with open(abs_path, encoding="utf-8") as f:
        return f.read()


def auto_watch_get_template(get_template):
    """Wraps get_template and adds a file listener for automatic .vue file reloading.

    In production mode, reuses the per-kernel Template widget without re-reading
    the file from disk or registering a watcher, and caches file contents across
    kernels. When HTTP Vue template delivery is enabled, serves templates via
    template_url in both production and development modes.
    """
    template_mod = sys.modules["ipyvue.Template"]
    has_source_url = "source_url" in template_mod.Template.class_traits()

    def _is_cacheable_comm(comm) -> bool:
        # Match ipyvue: a Template backed by DummyComm or a detached comm was never
        # sent to a frontend widget manager, so don't cache it in template_registry.
        return comm is not None and type(comm).__name__ != "DummyComm" and (not hasattr(comm, "kernel") or comm.kernel is not None)

    @functools.wraps(get_template)
    def wrapper(abs_path):
        norm_path = os.path.normpath(abs_path)
        resolved_path = os.path.abspath(norm_path)
        extra_kwargs: Dict[str, Any] = {}
        if has_source_url:
            extra_kwargs["source_url"] = os.path.basename(norm_path)

        if settings.main.mode == "production":
            template = template_mod.template_registry.get(norm_path)
            if template is not None and template.comm is not None:
                return template

            template_text = _read_text_cached(resolved_path)
            template = vue_templates.create_template(template_text, source_path=resolved_path, **extra_kwargs)
            if _is_cacheable_comm(template.comm):
                template_mod.template_registry[norm_path] = template
            return template

        if vue_templates.is_enabled():
            with open(norm_path, encoding="utf-8") as f:
                template_text = f.read()
            template = template_mod.template_registry.get(norm_path)
            if template is None or template.comm is None:
                template = vue_templates.create_template(template_text, source_path=resolved_path, **extra_kwargs)
                if _is_cacheable_comm(template.comm):
                    template_mod.template_registry[norm_path] = template
            else:
                vue_templates.update_template(template, template_text, source_path=resolved_path)
        else:
            template = get_template(abs_path)

        with kernel_context.without_context():
            reload.watch_file(abs_path, on_change=_update_templates)
        return template

    return wrapper


def cache_register_component_from_file(register_component_from_file):
    """Wraps ipyvue's register_component_from_file to cache file reads in production
    and serve components via component_url when HTTP Vue template delivery is enabled."""
    component_mod_vue = sys.modules["ipyvue.VueComponentRegistry"]
    has_source_url = "source_url" in component_mod_vue.VueComponent.class_traits()

    @functools.wraps(register_component_from_file)
    def wrapper(name, file_name, relative_to_file=None):
        in_production = settings.main.mode == "production"
        if not in_production and not vue_templates.is_enabled():
            return register_component_from_file(name, file_name, relative_to_file)

        # for backward compatibility with previous argument arrangement
        if name is None:
            name = file_name
            file_name = relative_to_file
            relative_to_file = None

        if relative_to_file:
            file_name = os.path.join(os.path.dirname(relative_to_file), file_name)
        abs_path = os.path.abspath(file_name)
        if in_production:
            content = _read_text_cached(abs_path)
        else:
            with open(abs_path, encoding="utf-8") as f:
                content = f.read()
        component_mod_vue.vue_component_files[abs_path] = name

        source_url = os.path.basename(abs_path) if has_source_url else None
        components = component_mod_vue.vue_component_registry
        comp = components.get(name)
        if comp is not None and comp.comm is not None:
            vue_templates.update_component(comp, content, source_path=abs_path, source_url=source_url)
        else:
            extra_kwargs: Dict[str, Any] = {}
            if source_url is not None:
                extra_kwargs["source_url"] = source_url
            components[name] = vue_templates.create_component(name, content, source_path=abs_path, **extra_kwargs)

    return wrapper


class ThreadDebugInfo:
    lock = threading.Lock()
    created = 0
    running = 0
    stopped = 0


Thread__init__ = threading.Thread.__init__
Thread__bootstrap = threading.Thread._bootstrap  # type: ignore


def _is_pool_worker_thread(args, kwargs) -> bool:
    # a concurrent.futures.ThreadPoolExecutor grows its pool lazily: the worker
    # thread is created by whoever happens to call submit() when no worker is idle.
    # Pool workers are shared infrastructure that outlive the request that spawned
    # them — inheriting the spawning kernel's context would pin that kernel's whole
    # state for the lifetime of the pool, and any code on the worker would see an
    # arbitrary, possibly closed, kernel context. Context must travel per submitted
    # job (a contextvars copy or an explicit capture), not per worker thread.
    target = kwargs.get("target")
    if target is None and len(args) >= 2:
        target = args[1]
    return getattr(target, "__module__", None) == "concurrent.futures.thread" and getattr(target, "__qualname__", None) == "_worker"


def WidgetContextAwareThread__init__(self, *args, **kwargs):
    Thread__init__(self, *args, **kwargs)
    with ThreadDebugInfo.lock:
        ThreadDebugInfo.created += 1

    self.current_context = None
    # if we do this for the dummy threads, we got into a recursion
    # since threading.current_thread will call the _DummyThread constructor
    is_dummy = "name" in kwargs and kwargs["name"] is not None and "Dummy-" in kwargs["name"]
    if not is_dummy and not _is_pool_worker_thread(args, kwargs):
        try:
            self.current_context = kernel_context.get_current_context()
        except RuntimeError:
            logger.debug(f"No context for thread {self._name}")


def WidgetContextAwareThread__bootstrap(self):
    with ThreadDebugInfo.lock:
        ThreadDebugInfo.running += 1
    try:
        _WidgetContextAwareThread__bootstrap(self)
    finally:
        with ThreadDebugInfo.lock:
            ThreadDebugInfo.running -= 1
            ThreadDebugInfo.stopped += 1


def _WidgetContextAwareThread__bootstrap(self):
    if not hasattr(self, "current_context"):
        # this happens when a thread was running before we patched
        return Thread__bootstrap(self)
    if self.current_context and self.current_context.kernel is None:
        # the context closed between thread creation and start (close() sets kernel to
        # None): run without a kernel context instead of crashing before _started is
        # set, which would hang the Thread.start() caller forever
        self.current_context = None
    if self.current_context:
        # we need to call this manually, because set_context_for_thread
        # uses this, and the original _bootstrap calls it too late for us
        self._set_ident()
        if kernel_context.async_context_id is not None:
            kernel_context.async_context_id.set(self.current_context.id)
        kernel_context.set_context_for_thread(self.current_context, self)
    try:
        # No `with self.current_context:` here: threading has not registered this thread yet, so
        # get_current_thread_key() would create a throw-away _DummyThread on enter and another on exit,
        # and leave a stale current_context["Dummy-N..."] entry behind for every started thread.
        # set_context_for_thread() above already maps this thread to its context.
        with pdb_guard():
            Thread__bootstrap(self)
    finally:
        self.current_context = None
        kernel_context.clear_context_for_thread(self)


_patched = False
global_widgets_dict = {}
global_templates_dict: Dict[Any, Any] = {}
widgets = context_dict_widgets()


def Output_enter(self):
    self._flush()

    def hook(msg):
        if msg["msg_type"] == "display_data":
            self.outputs += ({"output_type": "display_data", "data": msg["content"]["data"], "metadata": msg["content"]["metadata"]},)
            return None
        if msg["msg_type"] == "clear_output":
            self.outputs = ()
            return None
        return msg

    ip = get_ipython()
    if ip:
        ip.display_pub.register_hook(hook)


def Output_exit(self, exc_type, exc_value, traceback):
    ip = get_ipython()
    if ip:
        ip.display_pub._hooks.pop()


def patch_ipyreact():
    import ipyreact
    import ipyreact.module

    from . import esm

    ipyreact.module.define_module = esm.define_module
    ipyreact.module.get_module_names = esm.get_module_names
    # define_module is also exported top level
    ipyreact.define_module = esm.define_module

    # make this a no-op, we'll create the widget when needed
    ipyreact.importmap._update_import_map = lambda: None

def patch_ipyvue_performance():
    import functools
    from collections.abc import Iterable

    @functools.lru_cache(None)  # type: ignore
    def class_traits(cls, **metadata):
        # we cache it for performance reasons
        return cls.class_traits(**metadata)

    @functools.lru_cache(None)  # type: ignore
    def to_jsons_meta(cls):
        traits = class_traits(cls)
        callables = {}
        for name, trait in traits.items():
            to_json = trait.metadata.get("to_json")
            if to_json:
                callables[name] = to_json
        return callables

    def get_state_fast(self, key=None, drop_defaults=False):
        cls = type(self)
        traits = class_traits(cls, sync=True)  # type: ignore
        if key is None:
            keys = list(traits)
        elif isinstance(key, str):
            keys = [key]
        elif isinstance(key, Iterable):
            keys = list(key)
        else:
            raise ValueError("key must be a string, an iterable of keys, or None")
        state = {}
        to_jsons = to_jsons_meta(cls)  # type: ignore
        assert drop_defaults is False
        trait_values = self._trait_values
        for k in keys:
            if k not in trait_values:
                value = getattr(self, k)
            else:
                value = trait_values[k]
            if k in to_jsons:
                wire_value = to_jsons[k](value, self)
            else:
                # should we call _trait_to_json?
                wire_value = value
            state[k] = wire_value
        return state

    import ipyvue

    ipyvue.VueWidget.get_state = get_state_fast


def patch_ipyvue_esm():
    import ipyvue

    if not hasattr(ipyvue, "define_module"):
        # ipyvue without ES module support
        return

    import ipyvue.esm

    from . import esm_vue

    ipyvue.esm.define_module = esm_vue.define_module
    ipyvue.esm.get_module_names = esm_vue.get_module_names
    ipyvue.define_module = esm_vue.define_module


@solara.util.once
def patch_matplotlib():
    import matplotlib
    import matplotlib._pylab_helpers

    prev = matplotlib._pylab_helpers.Gcf.figs
    matplotlib._pylab_helpers.Gcf.figs = context_dict_user("matplotlib.pylab.figure_managers", prev)  # type: ignore

    RcParamsOriginal = matplotlib.RcParams
    counter = 0
    lock = threading.Lock()

    class RcParamsScoped(context_dict, matplotlib.RcParams):
        _was_initialized = False
        _without_kernel_dict: Dict[Any, Any]

        def __init__(self, *args, **kwargs) -> None:
            self._init()
            RcParamsOriginal.__init__(self, *args, **kwargs)

        def _init(self):
            nonlocal counter
            with lock:
                counter += 1
            self._user_dict_name = f"matplotlib.rcParams:{counter}"
            # this creates a copy of the CPython side of the dict
            self._without_kernel_dict = dict(zip(dict.keys(self), dict.values(self)))
            self._was_initialized = True

        def _set(self, key, val):
            # in matplotlib this directly calls dict.__setitem__
            # which would not call context_dict.__setitem__
            self[key] = val

        def _get(self, key):
            # same as _get
            return self[key]

        def clear(self):
            # in matplotlib .clear is effectively a no-op
            # see https://github.com/matplotlib/matplotlib/issues/25855
            pass
            # in the future, we may want to clear the context dict if this is fixed
            # self._get_context_dict().clear()

        def _get_context_dict(self) -> dict:
            if not self._was_initialized:
                # since we monkey patch the class after __init__ was called
                # we may have to do that later on
                self._init()
            context = kernel_context._get_current_context_or_none()
            if context is not None:
                if self._user_dict_name not in context.user_dicts:
                    # copy over the global settings when needed
                    context.user_dicts[self._user_dict_name] = self._without_kernel_dict.copy()
                return context.user_dicts[self._user_dict_name]
            else:
                return self._without_kernel_dict

    matplotlib.RcParams = RcParamsScoped
    matplotlib.rcParams.__class__ = RcParamsScoped
    # we chose to monkeypatch the class, instead of re-assiging to reParams for 2 reasons:
    # 1. the RcParams object could be imported in different namespaces
    # 2. the rcParams has extra methods, which means we have to otherwise monkeypatch the context_dict

    def cleanup():
        matplotlib._pylab_helpers.Gcf.figs = prev
        matplotlib.RcParams = RcParamsOriginal
        matplotlib.rcParams.__class__ = RcParamsOriginal

    return cleanup


def patch_heavy_imports():
    # patches that we only want to do if a package is imported, because they may slow down startup
    if "matplotlib" in sys.modules:
        patch_matplotlib()


_StackFrames = Tuple[Tuple[str, int, str], ...]


def _capture_stack() -> _StackFrames:
    """Return the stack of the caller as (filename, lineno, name) tuples, outermost first.

    This is the same stack as `traceback.format_stack()` gives, but it does not read or stat
    the source files, so it is cheap enough to call on every widget close.
    Use `_format_stack` to get the text.
    """
    frame = sys._getframe(1)
    frames = []
    while frame is not None:
        code = frame.f_code
        frames.append((code.co_filename, frame.f_lineno, code.co_name))
        frame = frame.f_back  # type: ignore
    frames.reverse()
    return tuple(frames)


def _format_stack(frames: _StackFrames) -> str:
    """Format the result of `_capture_stack` like `"".join(traceback.format_stack())`."""
    return "".join(traceback.format_list([traceback.FrameSummary(filename, lineno, name) for filename, lineno, name in frames]))


def patch():
    global _patched
    global global_widgets_dict
    if _patched:
        warnings.warn("patch() called twice")
        return
    _patched = True
    __builtins__["display"] = IPython.display.display

    try:
        import ipyreact

        del ipyreact
    except ModuleNotFoundError:
        pass
    else:
        patch_ipyreact()

    patch_ipyvue_esm()

    if "MPLBACKEND" not in os.environ:
        if ipykernel_version_major < 6:
            # changed in https://github.com/ipython/ipykernel/pull/591
            os.environ["MPLBACKEND"] = "module://ipykernel.pylab.backend_inline"
        else:
            os.environ["MPLBACKEND"] = "module://matplotlib_inline.backend_inline"
        # if matplotlib is already imported, we need to set the backend
        # similar to how matplotlib does it in it's __init__.py
        if "matplotlib" in sys.modules:
            import matplotlib

            matplotlib.rcParams["backend"] = os.environ.get("MPLBACKEND")

    if settings.main.experimental_performance:
        # this might be a bit too much
        # import traitlets
        # traitlets.TraitType._validate = lambda self, trait, value: value

        patch_ipyvue_performance()
    # the ipyvue.Template module cannot be accessed like ipyvue.Template
    # because the import in ipvue overrides it
    template_mod = sys.modules["ipyvue.Template"]
    template_mod.template_registry = context_dict_templates()  # type: ignore
    template_mod.get_template = auto_watch_get_template(template_mod.get_template)  # type: ignore

    # this module also imports get_template
    template_mod_vue = sys.modules["ipyvue.VueTemplateWidget"]
    template_mod_vue.get_template = template_mod.get_template  # type: ignore

    component_mod_vue = sys.modules["ipyvue.VueComponentRegistry"]
    component_mod_vue.vue_component_registry = context_dict_user("vue_component_registry", component_mod_vue.vue_component_registry)  # type: ignore
    component_mod_vue.vue_component_files = context_dict_user("vue_component_files", component_mod_vue.vue_component_files)  # type: ignore
    cached_register_component_from_file = cache_register_component_from_file(component_mod_vue.register_component_from_file)
    component_mod_vue.register_component_from_file = cached_register_component_from_file  # type: ignore
    template_mod.register_component_from_file = cached_register_component_from_file  # type: ignore
    if "ipyvue" in sys.modules:
        sys.modules["ipyvue"].register_component_from_file = cached_register_component_from_file  # type: ignore

    if ipywidget_version_major < 8:
        global_widgets_dict = ipywidgets.widget.Widget.widgets
        ipywidgets.widget.Widget.widgets = widgets  # type: ignore
    else:
        if hasattr(ipywidgets.widgets.widget, "_instances"):  # since 8.0.3
            global_widgets_dict = ipywidgets.widgets.widget._instances
            ipywidgets.widgets.widget._instances = widgets  # type: ignore
        elif hasattr(ipywidgets.widget.Widget, "_instances"):
            global_widgets_dict = ipywidgets.widget.Widget._instances
            ipywidgets.widget.Widget._instances = widgets  # type: ignore
        else:
            raise RuntimeError("Could not find _instances on ipywidgets version %r" % ipywidgets.__version__)
    threading.Thread.__init__ = WidgetContextAwareThread__init__  # type: ignore
    threading.Thread._bootstrap = WidgetContextAwareThread__bootstrap  # type: ignore
    # on CI we get a mypy error:
    # solara/server/patch.py:210: error: Cannot assign to a method
    #  solara/server/patch.py:210: error: Incompatible types in assignment (expression has type "classmethod[Any]",\
    #                                     variable has type "Callable[[VarArg(Any), KwArg(Any)], Any]")
    # not sure why we cannot reproduce that locally
    ipykernel.kernelbase.Kernel.instance = classmethod(kernel_instance_dispatch)  # type: ignore
    InteractiveShell.instance = classmethod(interactive_shell_instance_dispatch)  # type: ignore
    # on CI we get a mypy error:
    # solara/server/patch.py:211: error: Cannot assign to a method
    # solara/server/patch.py:211: error: Incompatible types in assignment (expression has type "classmethod[Any]", variable has type "Callable[[], Any]")
    # not sure why we cannot reproduce that locally
    ipykernel.kernelbase.Kernel.initialized = classmethod(kernel_initialized_dispatch)  # type: ignore
    ipywidgets.widgets.widget.get_ipython = get_ipython
    # TODO: find a way to actually monkeypatch get_ipython
    IPython.get_ipython = get_ipython

    ipywidgets.widgets.widget_output.Output.__enter__ = Output_enter
    ipywidgets.widgets.widget_output.Output.__exit__ = Output_exit

    original_close = ipywidgets.widget.Widget.close
    closed_ids = set()
    closed_stack: Dict[int, _StackFrames] = {}

    from ipyvue.ForceLoad import force_load_instance
    import solara.comm

    DummyComm = solara.comm.DummyComm

    def model_id_debug(self: ipywidgets.widgets.widget.Widget):
        comm = self.comm
        if comm is not None and not isinstance(comm, DummyComm):
            return comm.comm_id

        if comm is None and id(self) in closed_ids and id(self) in closed_stack:
            raise RuntimeError(f"Widget {type(self)} has been closed, the stacktrace when the widget was closed is:\n{_format_stack(closed_stack[id(self)])}")

        if comm is None or isinstance(comm, DummyComm) and force_load_instance.comm is not comm:
            stack = solara.comm.orphan_comm_stacks.get(comm)
            if stack:
                raise RuntimeError(
                    "Widget has no comm, you are probably using a widget that was created at app startup, the stacktrace when the widget was created is:\n"
                    + stack
                )
            else:
                raise RuntimeError("Widget has no comm, you are probably using a widget that was closed. The widget is:\n" + repr(self))

        return comm.comm_id

    ipywidgets.widget.Widget.model_id = property(model_id_debug)

    def close_widget_debug(self: ipywidgets.widgets.widget.Widget):
        # only in development mode, since this leaks memory
        # can be called during shutdown/gc, so we need to check if the module is still there
        if settings and settings.main.mode == "development":
            # a page can close thousands of widgets, so we only format the stack when we need the text
            closed_stack[id(self)] = _capture_stack()
            closed_ids.add(id(self))
        original_close(self)

    ipywidgets.widget.Widget.close = close_widget_debug
