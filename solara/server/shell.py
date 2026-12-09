import atexit
import io
import sys
from binascii import b2a_base64
from threading import local
import typing

import reacton.patch_display
from IPython.core.displaypub import DisplayPublisher
from IPython.core.formatters import PlainTextFormatter
from IPython.core.interactiveshell import InteractiveShell, InteractiveShellABC
from jupyter_client.session import Session, extract_header
from traitlets import Any, CBytes, Dict, Instance, Type, default
from traitlets.config import Config


def encode_images(obj):
    # no-op in ipykernel
    return obj


def json_clean(obj):
    # no-op in ipykernel
    return obj


# based on the zmq display publisher from ipykernel
# ideally this goes out of ipykernel
class SolaraDisplayPublisher(DisplayPublisher):
    """A display publisher that publishes data using a ZeroMQ PUB socket."""

    session = Instance(Session, allow_none=True)
    pub_socket = Any(allow_none=True)
    parent_header = Dict({})
    topic = CBytes(b"display_data")

    _thread_local = Any()
    _default_hook: typing.Optional[typing.Callable] = None

    def set_parent(self, parent):
        """Set the parent for outbound messages."""
        self.parent_header = extract_header(parent)

    def _flush_streams(self):
        """flush IO Streams prior to display"""
        sys.stdout.flush()
        sys.stderr.flush()

    @default("_thread_local")
    def _default_thread_local(self):
        """Initialize our thread local storage"""
        return local()

    @property
    def _hooks(self):
        if not hasattr(self._thread_local, "hooks"):
            # create new list for a new thread, seeded with the default hook if configured
            self._thread_local.hooks = [self._default_hook] if self._default_hook is not None else []
        return self._thread_local.hooks

    def publish(
        self,
        data,
        metadata=None,
        source=None,
        *,  # Enforce keyword-only arguments to match DisplayPublisher.publish
        transient=None,
        update=False,
        **kwargs,  # Make sure we're compatible with DisplayPublisher.publish
    ) -> None:
        """Publish a display-data message

        Parameters
        ----------
        data : dict
            A mime-bundle dict, keyed by mime-type.
        metadata : dict, optional
            Metadata associated with the data.
        transient : dict, optional, keyword-only
            Transient data that may only be relevant during a live display,
            such as display_id.
            Transient data should not be persisted to documents.
        update : bool, optional, keyword-only
            If True, send an update_display_data message instead of display_data.
        """
        self._flush_streams()
        if metadata is None:
            metadata = {}
        if transient is None:
            transient = {}
        self._validate_data(data, metadata)
        content = {}
        content["data"] = encode_images(data)
        content["metadata"] = metadata
        content["transient"] = transient

        msg_type = "update_display_data" if update else "display_data"

        # Use 2-stage process to send a message,
        # in order to put it through the transform
        # hooks before potentially sending.
        assert self.session is not None
        msg = self.session.msg(msg_type, json_clean(content), parent=self.parent_header)

        # Each transform either returns a new
        # message or None. If None is returned,
        # the message has been 'used' and we return.
        for hook in self._hooks:
            msg = hook(msg)
            if msg is None:
                return

        self.session.send(
            self.pub_socket,
            msg,
            ident=self.topic,
        )

    def clear_output(self, wait=False):
        """Clear output associated with the current execution (cell).

        Parameters
        ----------
        wait : bool (default: False)
            If True, the output will not be cleared immediately,
            instead waiting for the next display before clearing.
            This reduces bounce during repeated clear & display loops.

        """
        assert self.session is not None
        content = dict(wait=wait)
        self._flush_streams()
        msg = self.session.msg("clear_output", json_clean(content), parent=self.parent_header)
        for hook in self._hooks:
            msg = hook(msg)
            if msg is None:
                return

        self.session.send(
            self.pub_socket,
            msg,
            ident=self.topic,
        )

    def register_hook(self, hook):
        """
        Registers a hook with the thread-local storage.

        Parameters
        ----------
        hook : Any callable object

        Returns
        -------
        Either a publishable message, or `None`.
        The DisplayHook objects must return a message from
        the __call__ method if they still require the
        `session.send` method to be called after transformation.
        Returning `None` will halt that execution path, and
        session.send will not be called.
        """
        self._hooks.append(hook)

    def unregister_hook(self, hook):
        """
        Un-registers a hook with the thread-local storage.

        Parameters
        ----------
        hook : Any callable object which has previously been
            registered as a hook.

        Returns
        -------
        bool - `True` if the hook was removed, `False` if it wasn't
            found.
        """
        try:
            self._hooks.remove(hook)
            return True
        except ValueError:
            return False


class NoHistoryManager:
    """A history manager that stores nothing: a solara server runs no notebook cells.

    We used unittest.mock.Mock() before, but a Mock records every call and makes a child
    Mock per attribute that points back at its parent: reference cycles that only the
    cycle gc frees, for every kernel. This class has the attributes and methods that
    IPython's InteractiveShell and its magics use.
    """

    session_number = 0

    def __init__(self):
        self.input_hist_parsed: typing.List[str] = [""]
        self.input_hist_raw: typing.List[str] = [""]
        self.output_hist: typing.Dict[int, object] = {}
        self.output_hist_reprs: typing.Dict[int, str] = {}
        self.outputs: typing.Dict[int, typing.List[object]] = {}
        self.exceptions: typing.Dict[int, object] = {}
        self.dir_hist: typing.List[str] = []

    def store_inputs(self, *args, **kwargs) -> None:
        pass

    def store_output(self, *args, **kwargs) -> None:
        pass

    def reset(self, *args, **kwargs) -> None:
        pass

    def end_session(self, *args, **kwargs) -> None:
        pass

    def writeout_cache(self, *args, **kwargs) -> None:
        pass

    def get_range(self, *args, **kwargs) -> typing.Iterator[typing.Tuple[int, int, str]]:
        return iter(())

    def get_range_by_str(self, *args, **kwargs) -> typing.Iterator[typing.Tuple[int, int, str]]:
        return iter(())

    def get_tail(self, *args, **kwargs) -> typing.Iterator[typing.Tuple[int, int, str]]:
        return iter(())

    def search(self, *args, **kwargs) -> typing.Iterator[typing.Tuple[int, int, str]]:
        return iter(())


class SolaraInteractiveShell(InteractiveShell):
    display_pub_class = Type(SolaraDisplayPublisher)
    history_manager = Any()  # type: ignore
    display_pub: SolaraDisplayPublisher

    def __init__(self, *args, **kwargs):
        # IPython's ScriptMagics builds an argparse parser for each interpreter it finds
        # (%%bash, %%sh, %%python3, ...), for every shell, and formatting their help makes
        # reference cycles: about 370 objects per kernel for the cycle gc. A solara server
        # runs no notebook cells, so we generate none of them (%%script itself stays).
        # A config passed by the caller still wins.
        config = Config({"ScriptMagics": {"script_magics": []}})
        user_config = kwargs.pop("config", None)
        if user_config is not None:
            config.merge(user_config)
        super().__init__(*args, config=config, **kwargs)
        atexit.unregister(self.atexit_operations)

        if self.magics_manager:
            magic = self.magics_manager.registry["ScriptMagics"]
            atexit.unregister(magic.kill_bg_processes)

    def set_parent(self, parent):
        """Tell the children about the parent message."""
        self.display_pub.set_parent(parent)

    def init_sys_modules(self):
        pass  # don't create a __main__, it will cause a mem leak

    def init_prefilter(self):
        pass  # avoid consuming memory

    def init_history(self):
        self.history_manager = NoHistoryManager()  # type: ignore

    def init_completer(self):
        # IPython's IPCompleter keeps bound methods of itself, a reference cycle that only the
        # cycle gc frees, for every kernel. A solara server never completes code (our Kernel
        # does not use the shell for complete_request), so we do not create it.
        pass

    def _break_reference_cycles(self):
        """Break the reference cycles inside the parts of this shell, called when its kernel closes.

        The kernel then deletes the __dict__ of this shell, which breaks the cycles between the
        shell and its parts (they reference the shell as their traitlets parent). The parts also
        have cycles of their own, which we break here, so refcounting frees the closed shell
        without the cycle gc. Only the kernel and this shell reach these parts, so no late caller
        (for instance a thread that displays after its kernel closed) uses them.
        """
        # each Magics instance keeps its magic functions as bound methods of itself (we assign
        # new dicts, and never mutate the old ones, in case they are shared)
        magics_manager = self.magics_manager
        if magics_manager is not None:
            for magics in list(magics_manager.registry.values()):
                magics.magics = {magic_kind: {} for magic_kind in magics.magics}
            # the manager's own table holds aliases that reference the shell and, in IPython >= 9.18,
            # LazyMagic stand-ins that reference the manager; there the registry is also a dict
            # subclass that references the manager
            magics_manager.magics = {magic_kind: {} for magic_kind in magics_manager.magics}
            magics_manager.registry = {}
        # IPython < 9: the object inspector's code parser has the inspector as its traitlets parent
        inspector = getattr(self, "inspector", None)
        parser = getattr(inspector, "parser", None)
        if parser is not None and getattr(parser, "parent", None) is inspector:
            parser.parent = None
        # each formatter has its DisplayFormatter as traitlets parent, which holds the formatters
        display_formatter = self.display_formatter
        if display_formatter is not None:
            formatters = list(display_formatter.formatters.values())
            for name in ["ipython_display_formatter", "mimebundle_formatter"]:
                # these are made on first use, do not make them now
                if display_formatter.trait_has_value(name):
                    formatters.append(getattr(display_formatter, name))
            for formatter in formatters:
                if formatter.parent is display_formatter:
                    formatter.parent = None
                # the float printers of the text/plain formatter are lambdas that reference it
                if isinstance(formatter, PlainTextFormatter) and formatter.trait_has_value("type_printers"):
                    formatter.type_printers = {}

    def init_display_formatter(self):
        super().init_display_formatter()
        assert self.display_formatter is not None
        self.display_formatter.ipython_display_formatter = reacton.patch_display.ReactonDisplayFormatter()

        # matplotlib support for display(figure)
        # IPython.core.pylabtools has support for this, but it requires importing matplotlib
        # which would slow down startup, so we do it here using for_type using a string as argument.
        def encode_png(figure, **kwargs):
            f = io.BytesIO()
            format = "png"
            figure.savefig(f, format=format, **kwargs)
            bytes_data = f.getvalue()
            base64_data = b2a_base64(bytes_data, newline=False).decode("ascii")
            return base64_data

        formatter = self.display_formatter.formatters["image/png"]
        formatter.for_type("matplotlib.figure.Figure", encode_png)

    def init_display_pub(self):
        super().init_display_pub()
        self.display_pub._default_hook = self.display_in_reacton_hook
        # Materialize the Traitlets threading.local() before exposing the shell across threads.
        _ = self.display_pub._thread_local

    @staticmethod
    def display_in_reacton_hook(msg):
        """Will intercept a display call and add the display data to an output widget when in a reacton context/render function."""
        # similar to reacton.patch_display.publish
        from reacton.core import get_render_context

        rc = get_render_context(required=False)
        # only during the render phase we want to capture the display calls
        # during the reconsolidation phase we want to let the original display publisher do its thing
        # such as adding it to a output widget
        if rc is not None and not rc.reconsolidating and msg["msg_type"] == "display_data":
            from reacton.ipywidgets import Output

            Output(
                outputs=[
                    {
                        "output_type": "display_data",
                        "data": msg["content"]["data"],
                        "metadata": msg["content"]["metadata"],
                    }
                ]
            )
            return None  # do not send to the frontend
        return msg

    def reset(self, new_session=True, aggressive=False):
        # if we dont override this with a dummy, the unittests will take a long time
        # to exit. Hitting ctrl-c showed the following stacktrace:
        # Traceback (most recent call last):
        # File "/Users/maartenbreddels/miniconda3/envs/dev/lib/python3.9/site-packages/IPython/core/interactiveshell.py", line 3924, in atexit_operations
        #     self.reset(new_session=False)
        # File "/Users/maartenbreddels/miniconda3/envs/dev/lib/python3.9/site-packages/IPython/core/interactiveshell.py", line 1456, in reset
        #     self.displayhook.flush()
        # File "/Users/maartenbreddels/miniconda3/envs/dev/lib/python3.9/site-packages/IPython/core/displayhook.py", line 311, in flush
        #     gc.collect()
        # So this dummy will prevent that.
        pass


InteractiveShellABC.register(SolaraInteractiveShell)
