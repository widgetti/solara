import dataclasses
import gc
import logging
import sys
import threading
import time
import unittest.mock
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, TypeVar, cast

import pytest

import ipyvuetify as v
import react_ipywidgets as react
from typing_extensions import TypedDict

import solara
import solara.toestand
import solara as sol
from solara.util import IPYVUETIFY_V3
import solara.lab
import solara.toestand as toestand
import solara.server.kernel_context
from solara.server import kernel, kernel_context
from solara.toestand import Reactive, Ref, State, use_sync_external_store
import solara.settings
import pandas as pd

from .common import click

HERE = Path(__file__).parent


@dataclasses.dataclass(frozen=True)
class Bears:
    type: str
    count: int = dataclasses.field()


B = TypeVar("B", bound=Bears)


class BearReactive(Reactive[B]):
    def increase_population(self):
        self.update(count=self.get().count + 1)


bears: Bears = Bears(type="brown", count=1)


def get_storage(store):
    storage = store._storage
    if hasattr(storage, "_storage"):
        # this happens when mutation detection is used
        storage = storage._storage
    return storage


def test_store_bare():
    # no need for subclasses
    mock = unittest.mock.Mock()
    mock_change = unittest.mock.Mock()
    store = Reactive[dict]({"string": "foo", "int": 42})
    unsub = store.subscribe(mock)
    unsub_change = store.subscribe_change(mock_change)
    mock.assert_not_called()
    mock_change.assert_not_called()
    store.update(string="bar")
    mock.assert_called_with({"string": "bar", "int": 42})
    mock_change.assert_called_with({"string": "bar", "int": 42}, {"string": "foo", "int": 42})

    unsub()
    unsub_change()


def test_list_index_error():
    mock = unittest.mock.Mock()
    mock_change = unittest.mock.Mock()
    values = solara.reactive([1, 2, 3])
    item3 = Ref(values.fields[2])
    unsub = item3.subscribe(mock)
    unsub_change = item3.subscribe_change(mock_change)
    values.value = [1, 2, 4]
    mock.assert_called_with(4)
    mock_change.assert_called_with(4, 3)
    mock.reset_mock()
    mock_change.reset_mock()
    values.value = [1, 2]
    mock.assert_not_called()
    mock_change.assert_not_called()
    unsub()
    unsub_change()


def test_dict_index_error():
    mock = unittest.mock.Mock()
    mock_change = unittest.mock.Mock()
    values = solara.reactive({"a": 1, "b": 2, "c": 3})
    item3 = Ref(values.fields["c"])
    unsub = item3.subscribe(mock)
    unsub_change = item3.subscribe_change(mock_change)
    values.value = {"a": 1, "b": 2, "c": 4}
    mock.assert_called_with(4)
    mock_change.assert_called_with(4, 3)
    mock.reset_mock()
    mock_change.reset_mock()
    values.value = {"a": 1, "b": 2}
    mock.assert_not_called()
    mock_change.assert_not_called()
    unsub()
    unsub_change()


def test_subscribe():
    bear_store = BearReactive(bears)
    mock = unittest.mock.Mock()
    mock_type = unittest.mock.Mock()
    mock_count = unittest.mock.Mock()
    unsub = []
    unsub += [bear_store.subscribe(mock)]
    unsub += [Ref(bear_store.fields.type).subscribe(mock_type)]
    unsub += [Ref(bear_store.fields.count).subscribe(mock_count)]
    mock.assert_not_called()
    bear_store.update(type="purple")
    mock.assert_called_with(Bears(type="purple", count=1))
    mock_type.assert_called_with("purple")
    mock_count.assert_not_called()

    mock_type.reset_mock()
    bear_store.update(count=3)
    mock.assert_called_with(Bears(type="purple", count=3))
    mock_type.assert_not_called()
    mock_count.assert_called_with(3)
    for u in unsub:
        u()


def test_scopes(no_kernel_context):
    bear_store = BearReactive(bears)
    mock_global = unittest.mock.Mock()
    unsub = []
    unsub += [bear_store.subscribe(mock_global)]

    kernel_shared = kernel.Kernel()
    assert kernel_context.current_context[kernel_context.get_current_thread_key()] is None

    context1 = kernel_context.VirtualKernelContext(id="toestand-1", kernel=kernel_shared, session_id="session-1")
    context2 = kernel_context.VirtualKernelContext(id="toestand-2", kernel=kernel_shared, session_id="session-2")

    with context1:
        mock1 = unittest.mock.Mock()
        unsub += [bear_store.subscribe(mock1)]
    with context2:
        mock2 = unittest.mock.Mock()
        unsub += [bear_store.subscribe(mock2)]

    mock_global.assert_not_called()

    with context2:
        bear_store.update(type="purple")
    mock_global.assert_not_called()
    mock1.assert_not_called()
    mock2.assert_called_with(Bears(type="purple", count=1))
    mock2.reset_mock()

    with context1:
        bear_store.update(count=3)
    mock_global.assert_not_called()
    mock1.assert_called_with(Bears(type="brown", count=3))
    mock2.assert_not_called()
    mock1.reset_mock()

    bear_store.update(type="yellow")
    mock_global.assert_called_with(Bears(type="yellow", count=1))
    mock1.assert_not_called()
    mock2.assert_not_called()

    mock_global.reset_mock()
    for u in unsub:
        u()

    # make sure the use_reactive can be used outside of a kernel context
    reactives = [None, None]
    index = 0

    @solara.component
    def Page():
        reactive = solara.use_reactive(0)
        assert solara.server.kernel_context.get_current_context() is expected_context
        if reactives[index] is None:
            reactives[index] = reactive  # type: ignore
        solara.Info(str(reactive.value))

    with context1:
        expected_context = context1
        _, rc1 = react.render(Page(), handle_error=False)
        assert rc1.find(v.Alert).widget.children[0] == "0"
        assert reactives[0] is not None

    with context2:
        index = 1
        expected_context = context2
        _, rc2 = react.render(Page(), handle_error=False)
        assert rc2.find(v.Alert).widget.children[0] == "0"
        assert reactives[1] is not None

    expected_context = context1
    reactives[0].value = 1
    assert rc1.find(v.Alert).widget.children[0] == "1"
    assert rc2.find(v.Alert).widget.children[0] == "0"

    expected_context = context2
    reactives[1].value = 2
    assert rc1.find(v.Alert).widget.children[0] == "1"
    assert rc2.find(v.Alert).widget.children[0] == "2"

    assert reactives[0].value == 1
    assert reactives[1].value == 2
    with context1:
        assert reactives[0].value == 1
        assert reactives[1].value == 2

    with context1:
        rc1.close()
    with context2:
        rc2.close()


def test_kernel_close_purges_subscription_residue(no_kernel_context):
    # subscriptions made inside a kernel without a paired unsubscribe (e.g. by
    # Computed's auto-subscribe machinery) must not outlive the kernel: the
    # (listener, Context) tuples on process-lifetime stores pin the listener
    # closures and everything they capture (memory-usage-inspection.md, case
    # study 4). Same for the process-global on_kernel_start registrations that
    # Singleton/Computed instances create.
    import solara.lifecycle

    registry_before = len(solara.lifecycle._on_kernel_start_callbacks)
    store = Reactive("hello")  # process-lifetime store (module-level style)

    def listener_scopes(value_base) -> Set[str]:
        # subscriptions land on one of the wrapped storages (which one depends on
        # e.g. mutation detection); walk the chain and collect all scope ids
        scopes: Set[str] = set()
        current = value_base
        while isinstance(current, toestand.ValueBase):
            scopes |= set(current.listeners) | set(current.listeners2)
            current = getattr(current, "_storage", None)
        return scopes

    kernel_shared = kernel.Kernel()
    context = kernel_context.VirtualKernelContext(id="toestand-purge-1", kernel=kernel_shared, session_id="session-1")

    with context:
        # a Computed created inside a kernel (component-body style): reading it
        # auto-subscribes to `store` under this kernel's scope, and both the
        # Computed and its internal Singleton register on_kernel_start callbacks
        computed = toestand.Computed(lambda: store.value + "!", key="purge-test")
        assert computed.value == "hello!"
        assert context.id in listener_scopes(store)

    assert len(solara.lifecycle._on_kernel_start_callbacks) > registry_before
    context.close()

    # the closed kernel's scope is gone from the store (the Computed's
    # AutoSubscribeContextManager unsubscribed itself at kernel close)...
    assert context.id not in listener_scopes(store)
    # ...and the kernel-start registry is back at its previous size
    assert len(solara.lifecycle._on_kernel_start_callbacks) == registry_before


def test_computed_created_during_render_warns(no_kernel_context):
    toestand._warned_sites.clear()

    @solara.component
    def Page():
        derived = toestand.Computed(lambda: 1 + 1, key="in-render-warn")
        solara.Text(str(derived.value))

    kernel_shared = kernel.Kernel()
    context = kernel_context.VirtualKernelContext(id="toestand-warn-1", kernel=kernel_shared, session_id="session-1")
    with context:
        with pytest.warns(UserWarning, match="created during a render"):
            box, rc = react.render(Page(), handle_error=False)
    context.close()
    toestand._warned_sites.clear()


def test_unreleased_subscription_warns_at_kernel_close(no_kernel_context):
    toestand._warned_sites.clear()
    store = Reactive("hello")

    context = kernel_context.VirtualKernelContext(id="toestand-warn-2", kernel=kernel.Kernel(), session_id="session-1")
    with context:
        store.subscribe(lambda value: None)  # cleanup never called
    with pytest.warns(UserWarning, match="still active when its kernel closed"):
        context.close()

    # clean usage: cleanup called before close -> no warning
    toestand._warned_sites.clear()
    context2 = kernel_context.VirtualKernelContext(id="toestand-warn-3", kernel=kernel.Kernel(), session_id="session-1")
    with context2:
        unsubscribe = store.subscribe(lambda value: None)
        unsubscribe()
    import warnings as warnings_module

    with warnings_module.catch_warnings(record=True) as records:
        warnings_module.simplefilter("always")
        context2.close()
    assert not [r for r in records if "still active" in str(r.message)]
    toestand._warned_sites.clear()


def test_scopes_restore(no_kernel_context):
    kernel1 = kernel.Kernel()
    kernel2 = kernel.Kernel()
    assert kernel_context.current_context[kernel_context.get_current_thread_key()] is None

    context1 = kernel_context.VirtualKernelContext(id="toestand-1", kernel=kernel1, session_id="session-1")
    context2 = kernel_context.VirtualKernelContext(id="toestand-2", kernel=kernel2, session_id="session-2")

    from solara._stores import SharedStore

    reactive: solara.Reactive[int] = solara.Reactive(SharedStore(10))

    @solara.component
    def Page1():
        assert solara.server.kernel_context.get_current_context() is context1
        solara.Info(str(reactive.value))
        Page1b()

    @solara.component
    def Page1b():
        assert solara.server.kernel_context.get_current_context() is context1
        solara.Error(str(reactive.value))

    @solara.component
    def Page2():
        assert solara.server.kernel_context.get_current_context() is context2
        solara.Info(str(reactive.value))

    with context2:
        _, rc2 = react.render(Page2(), handle_error=False)
        assert rc2.find(v.Alert).widget.children[0] == "10"

    with context1:
        _, rc1 = react.render(Page1(), handle_error=False)
        assert rc1.find(v.Alert)[0].widget.children[0] == "10"

    reactive.value = 42
    assert rc1.find(v.Alert)[0].widget.children[0] == "42"
    assert rc2.find(v.Alert).widget.children[0] == "42"

    with context1:
        rc1.close()
    with context2:
        rc2.close()


def test_nested_update():
    # this effectively test the RLock vs Lock
    bear_store = BearReactive(bears)

    mock = unittest.mock.Mock()
    mock_type = unittest.mock.Mock()
    mock_count = unittest.mock.Mock()
    unsub = []
    unsub += [bear_store.subscribe(mock)]
    unsub += [Ref(bear_store.fields.type).subscribe(mock_type)]
    unsub += [Ref(bear_store.fields.count).subscribe(mock_count)]

    def reset_count(new_type):
        bear_store.update(count=0)

    Ref(bear_store.fields.type).subscribe(reset_count)
    Ref(bear_store.fields.type).value = "purple"
    mock.assert_any_call(Bears(type="purple", count=0))
    mock_type.assert_called_with("purple")
    mock_count.assert_called_with(0)
    for u in unsub:
        u()


def test_store_nested():
    @dataclasses.dataclass(frozen=True)
    class City:
        name: str
        population: int

    @dataclasses.dataclass(frozen=True)
    class Person:
        name: str
        height: float

    @dataclasses.dataclass(frozen=True)
    class Country:
        dicator: Person
        name: str
        cities: List[City] = dataclasses.field(default_factory=list)
        people: Dict[str, Person] = dataclasses.field(default_factory=dict)

    # no need for subclasses
    mock = unittest.mock.Mock()
    people = {"Jos": Person(name="Jos", height=1.8)}
    people_copy = people.copy()
    nl = Country(
        name="Netherlands",
        cities=[City(name="Amsterdam", population=1000000)],
        people=people,
        dicator=Person(name="Jos", height=1.8),
    )
    store = Reactive[Country](nl)
    unsub = store.subscribe(mock)
    mock.assert_not_called()
    country = store.fields
    population_accessor = Ref(store.fields.cities[0].population)
    assert population_accessor.get() == 1000000
    population_accessor.set(10)
    assert population_accessor.get() == 10

    mock.assert_called_with(
        Country(
            name="Netherlands",
            cities=[City(name="Amsterdam", population=10)],
            people=people_copy,
            dicator=Person(name="Jos", height=1.8),
        )
    )

    Ref(country.people["Jos"].height).set(1.9)
    assert people == people_copy
    mock.assert_called_with(
        Country(
            name="Netherlands",
            cities=[City(name="Amsterdam", population=10)],
            people={"Jos": Person(name="Jos", height=1.9)},
            dicator=Person(name="Jos", height=1.8),
        )
    )

    Ref(country.people["Jos"].height).value = 2.1
    assert people == people_copy
    mock.assert_called_with(
        Country(
            name="Netherlands",
            cities=[City(name="Amsterdam", population=10)],
            people={"Jos": Person(name="Jos", height=2.1)},
            dicator=Person(name="Jos", height=1.8),
        )
    )

    # TODO: new name?
    # Ref(country.people["Jos"].height).set(lambda x: x + 0.1)
    # mock.assert_called_with(
    #     Country(
    #         name="Netherlands",
    #         cities=[City(name="Amsterdam", population=10)],
    #         people={"Jos": Person(name="Jos", height=2.0)},
    #         dicator=Person(name="Jos", height=1.8),
    #     ),
    # )

    Ref(country.people).update(lambda x: {**x, "Maria": Person(name="Maria", height=1.7)})
    mock.assert_called_with(
        Country(
            dicator=Person(name="Jos", height=1.8),
            name="Netherlands",
            cities=[City(name="Amsterdam", population=10)],
            people={
                "Jos": Person(name="Jos", height=2.1),
                "Maria": Person(name="Maria", height=1.7),
            },
        )
    )
    Ref(country.dicator.height).set(2.0)
    mock.assert_called_with(
        Country(
            dicator=Person(name="Jos", height=2.0),
            name="Netherlands",
            cities=[City(name="Amsterdam", population=10)],
            people={
                "Jos": Person(name="Jos", height=2.1),
                "Maria": Person(name="Maria", height=1.7),
            },
        )
    )

    unsub()


def test_bear_store_basics():
    mock = unittest.mock.Mock()
    bear_store = BearReactive(bears)
    unsub = bear_store.subscribe(mock)
    mock.assert_not_called()
    bear_store.increase_population()
    mock.assert_called_with(Bears(type="brown", count=2))
    bear_store.increase_population()
    assert mock.call_count == 2
    mock.assert_called_with(Bears(type="brown", count=3))

    setter = bear_store.setter(bear_store.fields.count)
    setter(5)
    assert mock.call_count == 3
    mock.assert_called_with(Bears(type="brown", count=5))

    unsub()
    bear_store.increase_population()
    assert mock.call_count == 3

    # now test a subfield
    mock_count = unittest.mock.Mock()
    count = Ref(bear_store.fields.count)
    bear_store.subscribe(mock)
    count.subscribe(mock_count)
    count.set(4)
    assert count.get() == 4
    assert bear_store.get() == Bears(type="brown", count=4)
    mock.assert_called_with(Bears(type="brown", count=4))
    mock_count.assert_called_with(4)


def test_bear_store_basics_dict():
    class Bears(TypedDict):
        type: str
        count: int

    bears = Bears(type="brown", count=1)

    class BearReactive(Reactive[Bears]):
        def increase_population(self):
            self.update(count=self.get()["count"] + 1)

    mock = unittest.mock.Mock()
    bear_store = BearReactive(bears)
    unsub = bear_store.subscribe(mock)
    mock.assert_not_called()
    bear_store.increase_population()
    mock.assert_called_with(Bears(type="brown", count=2))
    bear_store.increase_population()
    assert mock.call_count == 2
    mock.assert_called_with(Bears(type="brown", count=3))

    setter = bear_store.setter(bear_store.fields["count"])  # type: ignore
    setter(5)  # type: ignore
    assert mock.call_count == 3
    mock.assert_called_with(Bears(type="brown", count=5))

    unsub()
    bear_store.increase_population()
    assert mock.call_count == 3


def test_bear_store_react():
    bear_store = BearReactive(bears)

    @react.component
    def BearCounter():
        bear_count = bear_store.use(lambda bear: bear.count)
        return sol.Info(f"{bear_count} bears around here")

    @react.component
    def Controls():
        return sol.Button("add bear", on_click=bear_store.increase_population)

    @react.component
    def App():
        with sol.VBox() as main:
            BearCounter()
            Controls()
        return main

    el = App()
    box, rc = react.render(el, handle_error=False)
    assert rc._find(v.Alert).widget.children[0] == "1 bears around here"
    click(rc._find(v.Btn).widget)
    assert rc._find(v.Alert).widget.children[0] == "2 bears around here"

    # the storage should live in the app context to support multiple users/connections
    kernel_shared = kernel.Kernel()
    context1 = kernel_context.VirtualKernelContext(id="bear-1", kernel=kernel_shared, session_id="session-1")
    context2 = kernel_context.VirtualKernelContext(id="bear-2", kernel=kernel_shared, session_id="session-2")
    rcs = []
    for context in [context1, context2]:
        with context:
            el = App()
            box, rc = react.render(el, handle_error=False)
            rcs.append(rc)
            # el = App()
            # box, rc = react.render(el, handle_error=False)
            assert rc._find(v.Alert).widget.children[0] == "1 bears around here"
            assert Ref(bear_store.fields.count).value == 1
            click(rc._find(v.Btn).widget)
            assert rc._find(v.Alert).widget.children[0] == "2 bears around here"
            assert Ref(bear_store.fields.count).value == 2

    rc = rcs[1]
    with context2:
        rc.render(el)
        assert Ref(bear_store.fields.count).value == 2
        assert rc._find(v.Alert).widget.children[0] == "2 bears around here"
        click(rc._find(v.Btn).widget)
        assert Ref(bear_store.fields.count).value == 3
        assert rc._find(v.Alert).widget.children[0] == "3 bears around here"

    rc = rcs[0]
    with context1:
        rc.render(el)
        assert Ref(bear_store.fields.count).value == 2
        assert rc._find(v.Alert).widget.children[0] == "2 bears around here"
        click(rc._find(v.Btn).widget)
        assert Ref(bear_store.fields.count).value == 3
        assert rc._find(v.Alert).widget.children[0] == "3 bears around here"
        click(rc._find(v.Btn).widget)
        assert Ref(bear_store.fields.count).value == 4
        assert rc._find(v.Alert).widget.children[0] == "4 bears around here"
        click(rc._find(v.Btn).widget)
        assert Ref(bear_store.fields.count).value == 5
        assert rc._find(v.Alert).widget.children[0] == "5 bears around here"

    rc = rcs[1]
    with context2:
        rc.render(el)
        assert Ref(bear_store.fields.count).value == 3
        assert rc._find(v.Alert).widget.children[0] == "3 bears around here"
        click(rc._find(v.Btn).widget)
        assert Ref(bear_store.fields.count).value == 4
        assert rc._find(v.Alert).widget.children[0] == "4 bears around here"
        Ref(bear_store.fields.count).value = 10
        assert rc._find(v.Alert).widget.children[0] == "10 bears around here"


def test_simplest():
    settings = State({"bears": 2, "theme": "dark"})
    unsub = settings.subscribe(print)  # noqa

    settings.update(theme="light")
    # prints: {"bears": 2, "theme": "light"}

    unsub()  # remove event listener
    theme_accessor = Ref(settings.fields["theme"])  # type: ignore

    # Now use it in a React component

    import react_ipywidgets as react

    renders = 0

    import solara as sol

    @react.component
    def ThemeInfo():
        # the lambda function here is called a selector, it 'selects' out the state you want
        # theme = settings.use(lambda state: state["theme"])
        theme = Ref(settings.fields["theme"]).use_value()  # type: ignore
        return sol.Info(f"Using theme {theme}")

    @react.component
    def ThemeSelector():
        theme, set_theme = Ref(settings.fields["theme"]).use_state()  # type: ignore
        with sol.ToggleButtonsSingle(theme, on_value=set_theme) as main:  # type: ignore
            sol.Button("dark")
            sol.Button("light")
        return main

    @react.component
    def Test():
        nonlocal renders
        renders += 1
        with sol.VBox() as main:
            ThemeInfo()
            ThemeSelector()
        return main

    box, rc = react.render(Test(), handle_error=False)
    assert rc._find(v.Alert).widget.children[0] == "Using theme light"
    assert rc._find(v.BtnToggle).widget.v_model == ("light" if IPYVUETIFY_V3 else 1)
    theme_accessor.set("dark")
    assert rc._find(v.Alert).widget.children[0] == "Using theme dark"
    assert rc._find(v.BtnToggle).widget.v_model == ("dark" if IPYVUETIFY_V3 else 0)
    rc._find(v.BtnToggle).widget.v_model = "light" if IPYVUETIFY_V3 else 1
    assert rc._find(v.Alert).widget.children[0] == "Using theme light"
    renders_before = renders
    settings.update(bears=3)
    assert renders == renders_before


@dataclasses.dataclass(frozen=True)
class Fish:
    fishes: int


F = TypeVar("F", bound=Fish)


class FishReactive(Reactive[F]):
    def jump(self):
        print("jump")  # noqa


@dataclasses.dataclass(frozen=True)
class AppStateComposite:
    bear: Bears
    fish: Fish


class AppState(Reactive[AppStateComposite]):
    bears: BearReactive

    def __post__init__(self):
        # for composite stores, manually create the substores
        self.bears = BearReactive(Ref(self.fields.bear))
        # it's ok not to have a substore for fish

    def eat(self):
        state = self.get()
        bears = state.bear.count
        fish = Fish(fishes=max(0, state.fish.fishes - bears))
        self.update(fish=fish)


def test_store_primitive():
    string_value = State("foo")
    mock = unittest.mock.Mock()
    unsub = string_value.subscribe(mock)
    mock.assert_not_called()
    string_value.set("bar")
    mock.assert_called_with("bar")
    unsub()


def test_store_computed():
    list_store = Reactive[list]([1, 2, 3])

    count = list_store.computed(len)
    last = list_store.computed(lambda x: x[-1] if x else None)

    assert count._auto_subscriber.value.reactive_used is None
    assert count.get() == 3
    assert count._auto_subscriber.value.reactive_used == {list_store}

    assert last._auto_subscriber.value.reactive_used is None
    assert last.get() == 3
    assert last._auto_subscriber.value.reactive_used == {list_store}
    mock = unittest.mock.Mock()
    mock_last = unittest.mock.Mock()
    unsub = count.subscribe(mock)
    unsub_last = last.subscribe(mock_last)
    mock.assert_not_called()
    mock_last.assert_not_called()
    list_store.set([1, 2, 3, 42])
    mock.assert_called_with(4)
    mock_last.assert_called_with(42)
    unsub()
    unsub_last()
    list_store.set([])
    mock.assert_called_with(4)
    mock_last.assert_called_with(42)


def test_app_composite():
    mock = unittest.mock.Mock()
    fish_state = Fish(fishes=4)
    app_state = AppStateComposite(bear=bears, fish=fish_state)
    app_store = AppState(app_state)
    app_store.subscribe(mock)

    assert app_store.get().bear.count == 1
    assert app_store.bears.get().count == 1
    assert app_store.get().fish.fishes == 4

    mock.assert_not_called()
    app_store.eat()
    assert app_store.get().fish.fishes == 3
    assert mock.call_count == 1
    mock.assert_called_with(AppStateComposite(bear=Bears(type="brown", count=1), fish=Fish(fishes=3)))

    app_store.bears.increase_population()  # type: ignore
    mock.assert_called_with(AppStateComposite(bear=Bears(type="brown", count=2), fish=Fish(fishes=3)))
    assert mock.call_count == 2
    assert app_store.get().bear.count == 2
    assert app_store.bears.get().count == 2
    assert app_store.get().fish.fishes == 3

    app_store.eat()
    assert app_store.get().fish.fishes == 1
    assert mock.call_count == 3
    mock.assert_called_with(AppStateComposite(bear=Bears(type="brown", count=2), fish=Fish(fishes=1)))
    app_store.eat()
    assert app_store.get().fish.fishes == 0
    assert mock.call_count == 4
    mock.assert_called_with(AppStateComposite(bear=Bears(type="brown", count=2), fish=Fish(fishes=0)))


@dataclasses.dataclass(frozen=True)
class AppInherit(Bears, Fish):
    pass


class AppStateInherit(BearReactive[AppInherit], FishReactive[AppInherit], Reactive[AppInherit]):
    def eat(self):
        state = self.get()
        bears = state.count
        self.update(fishes=max(0, state.fishes - bears))


def test_app_inherit():
    mock = unittest.mock.Mock()
    app = AppInherit(type="brown", count=1, fishes=4)
    app_store = AppStateInherit(app)
    app_store.subscribe(mock)

    assert app_store.get().count == 1
    assert app_store.get().fishes == 4

    mock.assert_not_called()
    app_store.eat()
    assert app_store.get().fishes == 3
    assert mock.call_count == 1
    mock.assert_called_with(AppInherit(type="brown", count=1, fishes=3))

    app_store.increase_population()
    mock.assert_called_with(AppInherit(type="brown", count=2, fishes=3))
    assert mock.call_count == 2
    assert app_store.get().count == 2
    assert app_store.get().count == 2
    assert app_store.get().fishes == 3

    app_store.eat()
    assert app_store.get().fishes == 1
    assert mock.call_count == 3
    mock.assert_called_with(AppInherit(type="brown", count=2, fishes=1))
    app_store.eat()
    assert app_store.get().fishes == 0
    assert mock.call_count == 4
    mock.assert_called_with(AppInherit(type="brown", count=2, fishes=0))


def test_use_external_store():
    state = {"a": 1, "b": 2, "c": 3}
    update = lambda: None  # noqa

    def subscribe(callback: Callable[[], None]) -> Callable[[], None]:
        nonlocal update
        update = callback

        def cleanup():
            nonlocal update
            update = lambda: None  # noqa

        return cleanup

    renders = 0
    state_last = {}

    @react.component
    def Test():
        nonlocal renders
        nonlocal state_last
        state_last = use_sync_external_store(subscribe, lambda: state)
        renders += 1
        return sol.Button()

    box, rc = react.render(Test(), handle_error=False)
    assert renders == 1
    update()
    assert renders == 1
    assert state_last == state
    state = state.copy()
    state["b"] = 12
    update()
    assert state_last == state
    assert renders == 2


# TODO:
# def test_store_scope_application():
#     import solara as sol
#     import solara.scope

#     bear_store = BearReactive({"type": "brown", "count": 1}, storage=sol.scope.application)
#     try:
#         assert bear_store.get() == {"type": "brown", "count": 1}

#         @react.component
#         def BearCounter():
#             bears = bear_store.use(lambda bear: bear.count)
#             # bears = app_store.use(lambda app: app.bear.count)
#             return sol.Info(f"{bears} bears around here")

#         @react.component
#         def Controls():
#             return sol.Button("add bear", on_click=bear_store.increase_population)

#         @react.component
#         def App():
#             with sol.VBox() as main:
#                 BearCounter()
#                 Controls()
#             return main

#         app = App()
#         box, rc = react.render(app, handle_error=False)

#         assert rc._find(v.Alert).widget.children[0] == "1 bears around here"
#         bear_store.increase_population()
#         assert rc._find(v.Alert).widget.children[0] == "2 bears around here"


#         storage_key = bear_store.storage_key
#         redis_dict = bear_store._storage.observable_dict
#         redis_dict[storage_key] = {"type": "brown", "count": 3}
#         # TODO: wait for the store to update
#         time.sleep(0.1)
#         # assert rc._find(v.Alert).wait_for_widget.children[0] == "3 bears around here"
#         # assert rc._find(v.Alert).wait_for_single().widget.children[0] == "3 bears around here"
#         rc._find(v.Alert).widget.children[0] == "3 bears around here"
#     finally:
#         bear_store._storage.delete()
def test_dataframe():
    mock = unittest.mock.Mock()
    import pandas as pd

    df = pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})
    df2 = df.copy()
    df2["a"] = [1, 2, 4]
    store = Reactive[pd.DataFrame](df)
    unsub = store.subscribe(mock)
    mock.assert_not_called()
    store.set(df)
    mock.assert_not_called()
    store.set(df2)
    mock.assert_called_with(df2)

    unsub()
    store.set(df)

    @solara.component
    def Test():
        df = store.use_value()
        return solara.Info(repr(id(df)))

    box, rc = solara.render(Test(), handle_error=False)

    if solara.settings.storage.mutation_detection:
        # a copy is made, so get a reference to the actual used object
        df = get_storage(store).value.public
    assert rc.find(v.Alert).widget.children[0] == repr(id(df))
    df2 = df2.copy()
    store.set(df2)
    if solara.settings.storage.mutation_detection:
        df2 = get_storage(store).value.public
    assert rc.find(v.Alert).widget.children[0] == repr(id(df2))

    @dataclasses.dataclass(frozen=True)
    class DataFrame:
        df: Optional[pd.DataFrame] = dataclasses.field()

    df_store = Reactive[DataFrame](DataFrame(df=df))
    mock.reset_mock()
    unsub = Ref(df_store.fields).subscribe(mock)
    mock.assert_not_called()
    df_store.set(DataFrame(df=df2))
    mock.assert_called_once()
    mock.reset_mock()
    Ref(df_store.fields.df).set(df)
    mock.assert_called_once()
    unsub()


def test_thread_local():
    def test1():
        assert solara.lab.thread_local.reactive_used is None

    t = threading.Thread(target=test1)
    t.start()
    t.join()

    def test2():
        myset: Set[solara.lab.ValueBase] = set()
        solara.lab.local.reactive_used = myset
        assert solara.lab.thread_local.reactive_used is myset

    t = threading.Thread(target=test2)
    t.start()
    t.join()

    def test3():
        assert solara.lab.thread_local.reactive_used is None

    t = threading.Thread(target=test3)
    t.start()
    t.join()


def test_reactive_auto_subscribe(kernel_context):
    x = Reactive(1)
    y = Reactive("hi")
    extra = Reactive("extra")
    count = Reactive(1)

    @solara.component
    def Test():
        if x.value == 0:
            _ = extra.value  # access conditional
        _ = x.value  # access twice
        return solara.IntSlider(label=y.value, value=x.value)

    @solara.component
    def Main():
        for i in range(count.value):
            Test()
        if count.value == 0:
            return solara.Info("no slider")

    box, rc = solara.render(Main(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 1
    x.value = 2
    assert rc.find(v.Slider).widget.v_model == 2
    y.value = "hello"
    assert rc.find(v.Slider).widget.label == "hello"
    assert len(get_storage(x).listeners2) == 1
    # force an extra listener
    x.value = 0
    # and remove it
    x.value = 1

    count.value = 2
    assert len(rc.find(v.Slider)) == 2
    assert len(get_storage(x).listeners2[kernel_context.id]) == 2
    x.value = 3
    assert rc.find(v.Slider)[0].widget.v_model == 3
    assert len(get_storage(x).listeners2[kernel_context.id]) == 2

    count.value = 1
    assert len(rc.find(v.Slider)) == 1
    count.value = 0
    assert len(rc.find(v.Slider)) == 0

    rc.close()
    assert not get_storage(x).listeners[kernel_context.id]
    assert not get_storage(x).listeners2[kernel_context.id]


def test_reactive_auto_subscribe_sub():
    bears = Reactive(Bears(type="brown", count=1))
    renders = 0

    ref = Ref(bears.fields.count)
    reactive_used = None

    @solara.component
    def Test():
        nonlocal reactive_used
        nonlocal renders
        reactive_used = toestand.thread_local.reactive_used
        renders += 1
        count = ref.value
        return solara.Info(f"{count} bears around here")

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Alert).widget.children[0] == "1 bears around here"
    assert reactive_used == {ref}
    ref.value += 1
    assert rc.find(v.Alert).widget.children[0] == "2 bears around here"
    assert reactive_used == {ref}
    # now check that we didn't listen to the whole object, just count changes
    renders_before = renders
    Ref(bears.fields.type).value = "pink"
    assert renders == renders_before


def test_reactive_auto_subscribe_cleanup(kernel_context):
    x = Reactive(1)
    y = Reactive("hi")
    renders = 0

    @solara.component
    def Test():
        nonlocal renders
        renders += 1
        if x.value == 42:
            _ = y.value  # access conditional
        if x.value == 0:
            _ = y.value  # access conditional
            x.value = 100
        return solara.IntSlider("test", value=x.value)

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 1
    assert renders == 1
    assert len(get_storage(x).listeners2) == 1
    assert len(get_storage(y).listeners2) == 0
    x.value = 42
    assert renders == 2
    assert len(get_storage(x).listeners2[kernel_context.id]) == 1
    assert len(get_storage(y).listeners2[kernel_context.id]) == 1

    # this triggers two renders, where during the first one we use y, but the seconds we don't
    x.value = 0
    assert rc.find(v.Slider).widget.v_model == 100
    assert len(get_storage(x).listeners2[kernel_context.id]) == 1
    # which means we shouldn't have a listener on y
    assert len(get_storage(y).listeners2[kernel_context.id]) == 0

    rc.close()
    assert not get_storage(x).listeners[kernel_context.id]
    assert not get_storage(y).listeners2[kernel_context.id]


def test_reactive_auto_subscribe_subfield_limit(kernel_context):
    bears = Reactive(Bears(type="brown", count=1))
    renders = 0
    reactive_used = None

    @solara.component
    def Test():
        nonlocal renders
        nonlocal reactive_used
        reactive_used = toestand.thread_local.reactive_used
        renders += 1
        _ = bears.value  # access it to trigger the subscription
        return solara.IntSlider("test", value=Ref(bears.fields.count).value)

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 1
    assert renders == 1
    assert reactive_used is not None
    assert len(reactive_used) == 2  # bears and bears.fields.count
    Ref(bears.fields.count).value = 2
    assert renders == 2
    assert len(reactive_used) == 2  # bears and bears.fields.count
    rc.close()
    assert not bears._storage.listeners[kernel_context.id]
    assert not bears._storage.listeners2[kernel_context.id]


def test_reactive_batch_update():
    count = Reactive(1)
    mock1 = unittest.mock.Mock()
    mock2 = unittest.mock.Mock()

    @solara.component
    def Test1():
        mock1(count.value)
        return solara.IntSlider("test", value=count.value)

    @solara.component
    def Test2():
        mock2(count.value)
        return solara.IntSlider("test", value=count.value)

    @solara.component
    def Test():
        Test1()
        Test2()

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider)[0].widget.v_model == 1
    assert rc.find(v.Slider)[1].widget.v_model == 1
    assert rc.render_count == 1
    assert mock1.call_count == 1
    assert mock2.call_count == 1
    count.value = 2
    assert mock1.call_count == 2
    assert mock2.call_count == 2
    assert rc.find(v.Slider)[0].widget.v_model == 2
    assert rc.find(v.Slider)[1].widget.v_model == 2
    assert mock1.call_count == 2
    assert mock2.call_count == 2
    assert rc.render_count == 2


def test_repr():
    x = Reactive(1)
    assert repr(x).startswith("<Reactive value=1")
    assert str(x) == "1"
    y = Reactive("hi")
    assert repr(y).startswith("<Reactive value='hi'")
    assert str(y) == "'hi'"

    class Foo:
        bar = Reactive(1)

    assert repr(Foo.bar).startswith("<Reactive Foo.bar value=1")
    assert str(Foo.bar) == "Foo.bar=1"

    bears = Reactive(Bears(type="brown", count=1))
    s = repr(bears.fields.count)
    assert s.startswith("<Field <Reactive value=Bears(type='brown', count=1)")
    assert s.endswith(".count>")


def test_use_reactive_update():
    control = Reactive(0)
    var1 = Reactive(1)
    var2 = Reactive(2)

    @solara.component
    def Test():
        var: Reactive[int]
        if control.value == 0:
            var = solara.use_reactive(var1)
        else:
            var = solara.use_reactive(var2)

        return solara.IntSlider("test: " + str(var.value), value=var)

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 1
    assert rc.find(v.Slider).widget.label == "test: 1"
    control.value = 1
    assert rc.find(v.Slider).widget.v_model == 2
    assert rc.find(v.Slider).widget.label == "test: 2"
    # the slider should be using the same reactive variable (var2)
    rc.find(v.Slider).widget.v_model = 1
    assert var2.value == 1
    assert rc.find(v.Slider).widget.label == "test: 1"
    rc.close()


def test_use_reactive_ref():
    reactive_var = Reactive({"a": 1})
    reactive_ref = Ref(reactive_var.fields["a"])

    reactive_ref_test: Optional[Reactive[int]] = None

    @solara.component
    def Test():
        nonlocal reactive_ref_test
        reactive_ref_test = solara.use_reactive(reactive_ref)
        return solara.IntSlider("test: " + str(reactive_ref.value), value=reactive_ref_test)

    box, rc = solara.render(Test(), handle_error=False)
    assert reactive_ref_test is not None
    assert reactive_ref_test.value == 1
    rc.close()


def test_use_reactive_on_change():
    control = Reactive(0)
    var1 = Reactive(1)
    var2 = Reactive(2)
    mock1 = unittest.mock.Mock()
    mock2 = unittest.mock.Mock()

    @solara.component
    def Test():
        var: Reactive[int]
        if control.value == 0:
            var = solara.use_reactive(var1, on_change=mock1)
        else:
            var = solara.use_reactive(var2, on_change=mock2)

        return solara.IntSlider("test", value=var)

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 1
    assert mock1.call_count == 0
    assert mock2.call_count == 0
    # if it changes downstream, it should trigger on_change
    rc.find(v.Slider).widget.v_model = 10
    assert mock1.call_count == 1
    assert mock2.call_count == 0

    control.value = 1
    assert mock1.call_count == 1
    assert mock2.call_count == 0
    assert rc.find(v.Slider).widget.v_model == 2
    rc.find(v.Slider).widget.v_model = 20
    assert mock1.call_count == 1
    assert mock2.call_count == 1

    control.value = 0
    assert rc.find(v.Slider).widget.v_model == 10
    rc.find(v.Slider).widget.v_model = 100
    assert mock1.call_count == 2
    assert mock2.call_count == 1

    rc.close()


def test_reactive_var_in_use_effect():
    var = Reactive(1)

    @solara.component
    def Test():
        def modify():
            var.value = 2

        solara.use_effect(modify)
        # note: just pass the value, not the reactive variable
        # otherwise the test passes. It is important *this*
        # component listens to the reactive variable.
        return solara.IntSlider("test", value=var.value)

    box, rc = solara.render(Test(), handle_error=False)
    assert rc.find(v.Slider).widget.v_model == 2


def test_singleton():
    from solara.toestand import Singleton

    calls = 0

    def factory():
        nonlocal calls
        calls += 1
        return Bears(type="brown", count=1)

    s = Singleton(factory)
    assert calls == 0
    assert s.get() == Bears(type="brown", count=1)
    assert calls == 1
    assert s.get() == Bears(type="brown", count=1)
    assert calls == 1


def test_computed():
    context_id = "1"
    from solara.toestand import Computed

    x = Reactive(1)
    y = Reactive(2)
    calls = 0

    def conditional_add():
        nonlocal calls
        calls += 1
        if x.value == 0:
            return 42
        else:
            return x.value + y.value

    z = Computed(conditional_add)
    assert z._auto_subscriber.value.reactive_used is None
    assert z.value == 3
    assert z._auto_subscriber.value.reactive_used == {x, y}
    # assert z._auto_subscriber.subscribed == 1
    assert len(get_storage(x).listeners[context_id]) == 0
    assert len(get_storage(x).listeners2[context_id]) == 1
    assert len(get_storage(y).listeners[context_id]) == 0
    assert len(get_storage(y).listeners2[context_id]) == 1
    assert calls == 1
    x.value = 2
    assert z.value == 4
    assert z._auto_subscriber.value.reactive_used == {x, y}
    assert calls == 2
    y.value = 3
    assert z.value == 5
    assert z._auto_subscriber.value.reactive_used == {x, y}
    assert calls == 3
    assert len(get_storage(x).listeners2[context_id]) == 1
    assert len(get_storage(y).listeners2[context_id]) == 1

    # now we do not depend on y anymore
    x.value = 0
    assert z.value == 42
    assert z._auto_subscriber.value.reactive_used == {x}
    assert len(get_storage(x).listeners2[context_id]) == 1
    assert len(get_storage(y).listeners2[context_id]) == 0
    assert calls == 4
    y.value = 4
    assert z.value == 42
    assert z._auto_subscriber.value.reactive_used == {x}
    assert calls == 4


def test_computed_reload(no_kernel_context):
    import solara.server.reload
    from solara.server.app import AppScript

    name = str(HERE / "toestand_computed_reload.py")
    # if we reload, the _type counter will reset, but we will not
    # execute all reactive variables again, which causes a mismatch between
    # the reactive variable id's
    solara.toestand.KernelStore._type_counter.clear()
    app = AppScript(name)
    app.init()
    try:
        assert len(app.routes) == 1
        route = app.routes[0]
        c = app.run()
        kernel_shared = kernel.Kernel()
        kernel_context = solara.server.kernel_context.VirtualKernelContext(id="1", kernel=kernel_shared, session_id="session-1")
        with kernel_context:
            root = solara.RoutingProvider(children=[c], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            kernel_context.app_object = rc
            text = rc.find(v.TextField)
            assert text.widget.v_model == "2.0"
            route.module.value_reactive.value = 2  # type: ignore
            module = route.module
            assert text.widget.v_model == "3.0"
            solara.server.reload.reloader.requires_reload = True
            assert solara.server.reload.reloader.on_change is not None
            solara.server.reload.reloader.on_change("notimportant.py")
            kernel_context.restart()
        solara.toestand.KernelStore._type_counter.clear()
        c = app.run()
        with kernel_context:
            route = app.routes[0]
            root = solara.RoutingProvider(children=[c], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            kernel_context.app_object = rc
            text = rc.find(v.TextField)
            assert text.widget.v_model == "3.0"
            assert route.module is not module
            route.module.value_reactive.value = 3  # type: ignore
            assert text.widget.v_model == "4.0"
    finally:
        app.close()


def test_pydantic_basic():
    from pydantic import BaseModel

    class Person(BaseModel):
        name: str
        height: float

    person = Reactive[Person](Person(name="Jos", height=1.8))
    assert person.get() == Person(name="Jos", height=1.8)
    assert person.get().name == "Jos"
    assert person.get().height == 1.8
    assert Ref(person.fields.name).get() == "Jos"
    assert Ref(person.fields.height).get() == 1.8

    person.set(Person(name="Maria", height=1.7))
    assert person.get() == Person(name="Maria", height=1.7)
    assert person.get().name == "Maria"
    assert person.get().height == 1.7
    assert Ref(person.fields.name).get() == "Maria"
    assert Ref(person.fields.height).get() == 1.7

    Ref(person.fields.height).set(2.0)
    assert person.get() == Person(name="Maria", height=2.0)
    assert person.get().name == "Maria"
    assert person.get().height == 2.0
    assert Ref(person.fields.name).get() == "Maria"
    assert Ref(person.fields.height).get() == 2.0


@pytest.fixture
def mutation_detection():
    current = solara.settings.storage.mutation_detection
    solara.settings.storage.mutation_detection = True
    try:
        yield
    finally:
        solara.settings.storage.mutation_detection = current


def test_mutate_initial_value(no_kernel_context, mutation_detection):
    initial_values: List[int] = [1, 2, 3]
    reactive = Reactive[List[int]](solara.toestand.mutation_detection_storage(initial_values))
    assert reactive.value == initial_values
    initial_values.append(4)
    with pytest.raises(ValueError, match="Reactive variable was initialized"):
        reactive.value = [3, 2, 1]
    kernel_shared = kernel.Kernel()
    context = kernel_context.VirtualKernelContext(id="toestand-1", kernel=kernel_shared, session_id="session-1")
    assert kernel_context.current_context[kernel_context.get_current_thread_key()] is None
    with pytest.raises(ValueError, match="Reactive variable was initialized"):
        with context:
            # reading the initial values should also trigger the error
            _ = reactive.value


@pytest.mark.skipif(not solara.settings.storage.mutation_detection, reason="only tests when SOLARA_STORAGE_MUTATION_DETECTION=1")
def test_mutate_initial_value_local(no_kernel_context, mutation_detection):
    initial_values: List[int] = [1, 2, 3]
    reactive_local = solara.reactive([4, 5, 6])

    @solara.component
    def Page():
        nonlocal reactive_local
        reactive_local = solara.use_reactive(initial_values)

    _, rc = react.render(Page(), handle_error=False)
    try:
        assert reactive_local.value == initial_values
        initial_values.append(4)
        with pytest.raises(ValueError, match="Reactive variable was initialized"):
            reactive_local.value = [3, 2, 1]
        kernel_shared = kernel.Kernel()
        context = kernel_context.VirtualKernelContext(id="toestand-1", kernel=kernel_shared, session_id="session-1")
        assert kernel_context.current_context[kernel_context.get_current_thread_key()] is None
        with pytest.raises(ValueError, match="Reactive variable was initialized"):
            with context:
                # reading the initial values should also trigger the error
                _ = reactive_local.value
    finally:
        rc.close()


def test_mutate_value_public_value():
    values = [1, 2, 3]

    reactive = Reactive[List[int]](solara.toestand.mutation_detection_storage(values))
    reactive.value.append(4)
    with pytest.raises(ValueError, match="Reactive variable was read when it had the value of \\[1, 2, 3\\].*"):
        reactive._storage.check_mutations()  # type: ignore


@pytest.mark.skipif(not solara.settings.storage.mutation_detection, reason="only tests when SOLARA_STORAGE_MUTATION_DETECTION=1")
def test_mutate_value_public_value_local():
    values = [1, 2, 3]
    reactive = solara.reactive(values)

    @solara.component
    def Page():
        nonlocal reactive
        reactive = solara.use_reactive(values)

    _, rc = react.render(Page(), handle_error=False)
    try:
        reactive.value.append(4)
        with pytest.raises(ValueError, match="Reactive variable was read when it had the value of \\[1, 2, 3\\].*"):
            _ = reactive.value
    finally:
        rc.close()


def test_mutate_value_set_value():
    values = [1, 2, 3]
    reactive = Reactive[List[int]](solara.toestand.mutation_detection_storage(values))
    new_values = [1, 2, 3, 4]
    reactive.value = new_values
    new_values.append(5)
    # print(reactive.value)
    with pytest.raises(ValueError, match="Reactive variable was set.*"):
        reactive._storage.check_mutations()  # type: ignore


def test_mutate_value_set_value_dataframe():
    # dataframes do not support simple equality checks
    # and we cannot have false equals(a, b) == False result when they
    # actually are equal
    df = pd.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]})
    df_orig = df.copy()
    reactive_df = Reactive[Optional[pd.DataFrame]](
        solara.toestand.mutation_detection_storage(cast(Optional[pd.DataFrame], None), equals=solara.util.equals_pickle)
    )
    assert reactive_df._storage.equals is solara.util.equals_pickle
    assert reactive_df._storage.equals(df, df_orig)
    reactive_df.value = df
    # .loc, not df["a"][0]: chained assignment is a silent no-op under pandas>=3 copy-on-write
    df.loc[0, "a"] = 100
    assert not reactive_df._storage.equals(df, df_orig)
    with pytest.raises(ValueError, match="Reactive variable was set.*"):
        reactive_df._storage.check_mutations()  # type: ignore


# Lazy initialization in KernelStore.get() is guarded by a lock. Originally one global
# class-level lock guarded *every* store; it was then split per-store; and finally made
# per-(reactive, kernel) by living on the kernel context (keyed by storage_key) for kernel
# scopes, with a per-instance lock kept for the global scope. These tests pin down the
# resulting properties: different stores don't block each other, the same store in different
# kernels doesn't serialize, and the deadlock-diagnostic timeout still fires for genuine
# same-scope contention.
#
# The threaded tests are deterministic (handoff via threading.Event; completion is observed
# via a "done" event with a generous timeout rather than a tight join window, so a correct
# run never flakes on a slow CI box) and self-cleaning (a finally block releases every lock
# so even a failing run leaves no thread stuck holding a lock, which would poison later tests).


def test_lazy_init_lock_is_per_store():
    """A store's lazy init must not block an unrelated store's lazy init.

    Thread 1 enters store A's ``initial_value`` and parks there while holding A's init lock.
    The main thread then asks an unrelated store B for its value; with a per-store lock B
    initializes immediately, with a global lock B blocks behind A (``b_done`` never fires).
    """
    a_initializing = threading.Event()
    release_a = threading.Event()
    b_done = threading.Event()
    b_value: List[str] = []

    def factory_a():
        a_initializing.set()  # we are inside A.get(), holding A's init lock
        assert release_a.wait(timeout=10), "test bug: A was never released"
        return "a"

    store_a = toestand.KernelStoreFactory(factory_a, key="per-store-lock-a")
    store_b = toestand.KernelStoreFactory(lambda: "b", key="per-store-lock-b")
    # distinct stores must not share an init lock; the threaded handoff below proves B does not
    # block on A (see test_init_lock_distinct_per_kernel for the per-kernel object-identity check)

    def get_b():
        b_value.append(store_b.get())
        b_done.set()

    t1 = threading.Thread(target=store_a.get, daemon=True)
    t2 = threading.Thread(target=get_b, daemon=True)
    try:
        t1.start()
        assert a_initializing.wait(timeout=10), "thread 1 never entered A's initial_value"
        # A is parked mid-init holding its init lock. B is a different store and must not block.
        t2.start()
        assert b_done.wait(timeout=10), "store B's lazy init blocked on store A's — the init lock is shared (global) across stores"
        assert b_value == ["b"]
    finally:
        release_a.set()
        t1.join(timeout=10)
        t2.join(timeout=10)


def test_lazy_init_does_not_deadlock_across_stores_via_user_lock():
    """A store whose ``initial_value`` takes a user lock must not deadlock another store.

    ``initial_value`` runs arbitrary user code, which may acquire a lock the application
    already has. That sets up a lock-ordering inversion against the init lock::

        main thread : user_lock -> init lock   (holds user lock, then reads store A)
        b    thread : init lock  -> user_lock   (reads store B, whose init takes user lock)

    With one global init lock the two stores alias the same lock, so the two orderings form
    an A/B–B/A deadlock. With a per-store lock no shared lock exists.

    ``user_lock`` is acquired with a timeout inside the factory so that, on the buggy
    (global-lock) code, the deadlock resolves itself after the assertion instead of hanging
    the whole test session.
    """
    user_lock = threading.Lock()
    b_holds_init_lock = threading.Event()
    a_done = threading.Event()
    a_value: List[str] = []

    def factory_b():
        # initial_value that "calls a lock"; runs while holding store B's init lock
        b_holds_init_lock.set()
        if user_lock.acquire(timeout=15):
            user_lock.release()
        return "b"

    def get_a():
        a_value.append(store_a.get())
        a_done.set()

    store_a = toestand.KernelStoreFactory(lambda: "a", key="deadlock-a")
    store_b = toestand.KernelStoreFactory(factory_b, key="deadlock-b")

    t_b = threading.Thread(target=store_b.get, daemon=True)
    t_a = threading.Thread(target=get_a, daemon=True)

    user_lock.acquire()
    try:
        t_b.start()
        assert b_holds_init_lock.wait(timeout=10), "store B never reached its initial_value"
        # store B now holds its init lock and is blocked on user_lock (held by us).
        # Reading the unrelated store A must not need store B's lock.
        t_a.start()
        assert a_done.wait(timeout=10), "reading store A blocked while store B was initializing — the init lock is shared (global) across stores"
        assert a_value == ["a"]
    finally:
        user_lock.release()  # let store B's initial_value finish
        t_b.join(timeout=15)
        t_a.join(timeout=15)


def test_init_lock_timeout_logs_error(monkeypatch):
    """A stuck init lock logs a throttled error naming the variable, with thread stacks.

    One thread parks inside ``initial_value`` (holding the init lock); a second thread then
    reads the same store, times out acquiring the lock, and should log an error that keeps
    retrying until the first thread is released.

    The record is captured by our own handler (appended *before* the event is set) instead of
    via ``caplog``, to avoid racing the record's propagation to caplog's root handler.
    """
    monkeypatch.setattr(solara.settings.storage, "init_lock_timeout", 0.05)
    monkeypatch.setattr(solara.settings.storage, "init_lock_warning_cooldown", 60.0)

    holding = threading.Event()
    release = threading.Event()
    logged = threading.Event()
    captured: List[logging.LogRecord] = []

    def factory():
        holding.set()
        assert release.wait(timeout=10), "test bug: holder was never released"
        return "value"

    store = toestand.KernelStoreFactory(factory, key="init-lock-timeout")

    class _Handler(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.ERROR:
                captured.append(record)
                logged.set()

    handler = _Handler()
    logging.getLogger("solara.toestand").addHandler(handler)

    holder = threading.Thread(target=store.get, daemon=True)
    waiter_result: List[str] = []
    waiter = threading.Thread(target=lambda: waiter_result.append(store.get()), daemon=True)
    try:
        holder.start()
        assert holding.wait(timeout=10), "holder never entered initial_value"
        waiter.start()
        assert logged.wait(timeout=10), "no timeout error was logged while the init lock was held"
        message = captured[0].getMessage()
        assert "init-lock-timeout" in message  # names the variable
        assert "Thread stacks:" in message  # dumps stacks so the stuck thread is visible
    finally:
        release.set()
        logging.getLogger("solara.toestand").removeHandler(handler)
        holder.join(timeout=10)
        waiter.join(timeout=10)
    assert waiter_result == ["value"]  # the waiting get() still completed once the lock was released


def test_init_lock_warning_cooldown(monkeypatch, caplog):
    """Repeated timeouts for the same store are throttled to one warning per cooldown."""
    monkeypatch.setattr(solara.settings.storage, "init_lock_warning_cooldown", 60.0)
    store = toestand.KernelStoreFactory(lambda: "value", key="init-lock-cooldown")

    with caplog.at_level(logging.ERROR, logger="solara.toestand"):
        store._warn_init_lock_timeout(0.05, "scope")
        store._warn_init_lock_timeout(0.05, "scope")  # within cooldown -> suppressed
        assert len(caplog.records) == 1
        # pretend the previous warning happened longer ago than the cooldown
        store._init_lock_warning_time = time.monotonic() - 61.0
        store._warn_init_lock_timeout(0.05, "scope")
        assert len(caplog.records) == 2


def test_init_lock_timeout_disabled(monkeypatch, caplog):
    """A non-positive timeout disables the warning and waits indefinitely (no error logged)."""
    monkeypatch.setattr(solara.settings.storage, "init_lock_timeout", 0.0)

    holding = threading.Event()
    release = threading.Event()
    waiter_done = threading.Event()
    result: List[str] = []

    def factory():
        holding.set()
        assert release.wait(timeout=10), "test bug: holder was never released"
        return "value"

    store = toestand.KernelStoreFactory(factory, key="init-lock-disabled")

    # one thread holds the init lock by parking inside initial_value; another then reads the
    # same store and must block silently (no warning) because the timeout is disabled
    def get_waiter():
        result.append(store.get())
        waiter_done.set()

    holder = threading.Thread(target=store.get, daemon=True)
    waiter = threading.Thread(target=get_waiter, daemon=True)
    try:
        with caplog.at_level(logging.ERROR, logger="solara.toestand"):
            holder.start()
            assert holding.wait(timeout=10), "holder never entered initial_value"
            waiter.start()
            # while the holder holds the lock the waiter can never finish, regardless of timing,
            # and with the timeout disabled it must not log a warning either
            assert not waiter_done.wait(timeout=0.3)
            assert caplog.records == []
    finally:
        release.set()
        assert waiter_done.wait(timeout=10), "waiter did not complete after the lock was released"
        holder.join(timeout=10)
        waiter.join(timeout=10)
    assert result == ["value"]


def test_init_lock_released_when_initial_value_raises():
    """If initial_value() raises, the init lock is released so a later get() can retry."""
    calls: List[int] = []

    def factory():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return "value"

    store = toestand.KernelStoreFactory(factory, key="init-lock-raise")
    with pytest.raises(RuntimeError, match="boom"):
        store.get()
    # the lock must be free again — prove it from another thread so RLock reentrancy can't mask a leak
    done = threading.Event()
    result: List[str] = []

    def retry():
        result.append(store.get())
        done.set()

    t = threading.Thread(target=retry, daemon=True)
    t.start()
    assert done.wait(timeout=10), "init lock leaked after initial_value raised"
    t.join(timeout=10)
    assert result == ["value"]
    assert len(calls) == 2


def test_init_lock_is_per_kernel(no_kernel_context):
    """Initializing the same reactive in two different kernels must not serialize.

    Kernel 1 parks inside the factory while holding kernel 1's init lock for the reactive;
    kernel 2 initializing the SAME reactive must proceed immediately because it uses kernel 2's
    own (per-context) lock. With a per-instance lock shared across kernels, kernel 2 would block
    behind kernel 1 and ``k2_done`` would never fire.
    """
    kernel_shared = kernel.Kernel()
    context1 = kernel_context.VirtualKernelContext(id="oc-kernel-1", kernel=kernel_shared, session_id="s1")
    context2 = kernel_context.VirtualKernelContext(id="oc-kernel-2", kernel=kernel_shared, session_id="s2")

    k1_initializing = threading.Event()
    release_k1 = threading.Event()
    k2_done = threading.Event()
    k2_value: List[str] = []

    def factory():
        ctx = solara.server.kernel_context.get_current_context()
        if ctx.id == "oc-kernel-1":
            k1_initializing.set()
            assert release_k1.wait(timeout=10), "test bug: kernel 1 never released"
        return f"value-{ctx.id}"

    store = toestand.KernelStoreFactory(factory, key="per-kernel-init")

    def init_k1():
        with context1:
            store.get()

    def init_k2():
        with context2:
            k2_value.append(store.get())
            k2_done.set()

    t1 = threading.Thread(target=init_k1, daemon=True)
    t2 = threading.Thread(target=init_k2, daemon=True)
    try:
        t1.start()
        assert k1_initializing.wait(timeout=10), "kernel 1 never entered the factory"
        # kernel 1 is parked mid-init holding kernel 1's lock; kernel 2 must not block on it
        t2.start()
        assert k2_done.wait(timeout=10), "kernel 2 blocked behind kernel 1 — the init lock is shared across kernels"
        assert k2_value == ["value-oc-kernel-2"]
    finally:
        release_k1.set()
        t1.join(timeout=10)
        t2.join(timeout=10)


def test_init_lock_distinct_per_kernel(no_kernel_context):
    """Each kernel gets its own init lock for the same reactive, living on the context."""
    kernel_shared = kernel.Kernel()
    context1 = kernel_context.VirtualKernelContext(id="oc-distinct-1", kernel=kernel_shared, session_id="s1")
    context2 = kernel_context.VirtualKernelContext(id="oc-distinct-2", kernel=kernel_shared, session_id="s2")
    store = toestand.KernelStoreFactory(lambda: "v", key="per-kernel-distinct")

    with context1:
        assert store.get() == "v"
    with context2:
        assert store.get() == "v"

    key = store.storage_key
    # the lock lives on the context (so it dies with the context — no leak) and is distinct per kernel
    assert key in context1.init_locks
    assert key in context2.init_locks
    assert context1.init_locks[key] is not context2.init_locks[key]


def test_init_lock_in_global_scope_uses_per_instance_lock(no_kernel_context):
    """With no kernel context, the scope is global and lazy init uses the per-instance lock."""
    store = toestand.KernelStoreFactory(lambda: "v", key="global-scope-init")
    scope_dict, scope_id, context = store._get_dict()
    assert scope_id == "global"
    assert context is None  # no kernel context -> global scope, per-instance lock
    assert store.get() == "v"  # lazy init works through the global (per-instance) lock


def _listener_count(value_base, scope_id: str) -> int:
    count = 0
    current = value_base
    while isinstance(current, toestand.ValueBase):
        count += len(current.listeners.get(scope_id, ()))
        count += len(current.listeners2.get(scope_id, ()))
        current = getattr(current, "_storage", None)
    return count


@pytest.mark.parametrize("read_before_close", [False, True])
def test_auto_subscribe_close_cleans_active_run(no_kernel_context, monkeypatch, read_before_close):
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = Reactive("value")
    context = kernel_context.VirtualKernelContext(id=f"active-{read_before_close}", kernel=kernel.Kernel(), session_id="session")
    with context:
        manager = toestand.AutoSubscribeContextManager(lambda: None)

    entered = threading.Event()
    release = threading.Event()
    errors = []

    def run():
        try:
            with context, manager:
                if read_before_close:
                    assert store.value == "value"
                entered.set()
                assert release.wait(timeout=5)
                if not read_before_close:
                    assert store.value == "value"
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=5)
    context.close()
    assert _listener_count(store, context.id) == 0

    release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    if errors:
        raise errors[0]
    assert _listener_count(store, context.id) == 0


def test_discarded_singleton_preserves_shared_explicit_key(no_kernel_context, monkeypatch):
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    calls = 0

    def create():
        nonlocal calls
        calls += 1
        return object()

    permanent = toestand.Singleton(create, key="shared-explicit-key")
    context = kernel_context.VirtualKernelContext(id="shared-key", kernel=kernel.Kernel(), session_id="session")
    with context:
        value = permanent.value
        transient = toestand.Singleton(create, key="shared-explicit-key")
        assert transient.value is value
    del transient
    gc.collect()
    with context:
        assert permanent.value is value
    assert calls == 1
    context.close()


@pytest.mark.parametrize("cls", [solara.toestand.Singleton, solara.toestand.Computed])
def test_unregistered_singleton_and_computed_are_freed_without_gc(cls, kernel_context):
    import gc
    import weakref

    instance = cls(lambda: 1)
    assert instance.value == 1
    # what an unmount or a kernel close does: drop the on_kernel_start registrations
    instance._on_kernel_start_cleanup()
    if isinstance(instance, solara.toestand.Computed):
        instance._auto_subscriber._on_kernel_start_cleanup()
    ref = weakref.ref(instance)
    gc.collect()
    gc.disable()
    try:
        del instance
        # the reset closure holds the instance weakly, so reference counting alone frees it
        assert ref() is None
    finally:
        gc.enable()


class _NeverEqualRow:
    """Mimics an ORM row loaded in a fresh session (identity equality, never compares equal)."""

    def __init__(self, row_id: int = 0):
        self.id = row_id

    def __eq__(self, other: object) -> bool:
        return self is other

    __hash__ = object.__hash__


def test_computed_listener_reading_value_does_not_self_subscribe(kernel_context):
    """Computed.on_change must exit its auto-subscriber before calling s.set(value)."""
    source = Reactive(0)
    calls = 0

    @solara.lab.computed
    def derived():
        nonlocal calls
        calls += 1
        return _NeverEqualRow(source.value)

    unsub = derived.subscribe_change(lambda _new, _old: derived.value)
    try:
        assert derived.value.id == 0
        source.value = 1  # listener reads derived.value during fire()
        source.value = 2  # would hit RecursionError if derived subscribed to itself
    finally:
        unsub()

    assert calls == 3
    manager = cast(toestand.Computed, derived)._auto_subscriber.peek()
    assert derived not in manager.subscribed


def test_computed_recompute_effect_reading_value_does_not_recurse(kernel_context):
    """A Computed initialized outside render must not subscribe to reads in a synchronous Reacton effect."""
    auth_user = Reactive(1)
    items = Reactive(["item-1"])
    loaded_for = Reactive(1)
    effect_errors: List[BaseException] = []

    @solara.lab.computed
    def current_user():
        return _NeverEqualRow(auth_user.value)

    @solara.lab.computed
    def viewer_id():
        return current_user.value.id

    # First evaluation outside any RenderContext -> auth_user -> current_user captures rc=None.
    assert current_user.value.id == 1

    @solara.component
    def Page():
        vid = viewer_id.value

        def sync_items():
            try:
                user = current_user.value
                has_items = bool(items.value)
                if loaded_for.value != user.id and has_items:
                    loaded_for.set(user.id)
                    items.set([])
            except BaseException as exc:
                effect_errors.append(exc)
                raise

        solara.use_effect(sync_items, dependencies=[vid])
        return solara.Text(f"viewer={vid}")

    _, rc = solara.render(Page(), handle_error=False)
    try:
        # Triggers current_user.on_change -> fire -> Context(rc).__exit__ -> rc.render -> sync_items.
        auth_user.value = 2
        assert effect_errors == []
        assert items.value == []
    finally:
        rc.close()


def test_computed_dropped_dependency_unsubscribed_before_fire(kernel_context):
    """When a Computed drops a dependency, a listener notified by that update must not re-trigger via it."""
    use_b = Reactive(True)
    b = Reactive(10)
    calls = 0

    @solara.lab.computed
    def derived():
        nonlocal calls
        calls += 1
        return b.value if use_b.value else 0

    def on_derived_change(new, _old):
        if new == 0:
            b.value = 99

    unsub = derived.subscribe_change(on_derived_change)
    try:
        assert derived.value == 10
        assert calls == 1
        use_b.value = False
        assert derived.value == 0
        assert calls == 2
    finally:
        unsub()


def _run_in_threads(context, **targets):
    """Run each target in a thread named after its keyword, in the given kernel context."""
    errors = []

    def run(target):
        try:
            with context:
                target()
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(target,), name=name) for name, target in targets.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    if errors:
        raise errors[0]


def test_computed_concurrent_recompute_does_not_leak_reactive_watch(kernel_context):
    # https://github.com/widgetti/solara/issues/1256
    # t2 enters the same context manager as t1 with the watch of `outer`, and t1 exits first
    x = Reactive(0)
    t1_inside_inner = threading.Event()
    t2_inside_inner = threading.Event()
    t1_exited_inner = threading.Event()
    t2_recomputed_x = threading.Event()

    @solara.lab.computed
    def inner():
        value = x.value
        name = threading.current_thread().name
        if name == "t1":
            t1_inside_inner.set()
            assert t2_inside_inner.wait(5)
        elif name == "t2":
            t2_inside_inner.set()
            assert t1_exited_inner.wait(5)
        return value

    class Row:
        """A value that never compares equal to another instance, like a fresh ORM row."""

    @solara.lab.computed
    def outer():
        if threading.current_thread().name == "t2" and not t2_recomputed_x.is_set():
            t2_recomputed_x.set()
            x.set(x.peek() + 1)  # recomputes inner on t2, while t2's watch is the one of outer
        inner.value
        return Row()

    assert isinstance(outer.value, Row)
    watch_after_recompute = []

    def t1():
        x.set(1)
        t1_exited_inner.set()
        watch_after_recompute.append(toestand.thread_local.reactive_watch)
        outer.value
        # with the watch of outer leaked into this thread, outer subscribes to itself, and
        # since it never compares equal, this set would never stop firing (RecursionError)
        x.set(100)

    def t2():
        assert t1_inside_inner.wait(5)
        cast(toestand.Computed, outer)._auto_subscriber.value.on_change()

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert watch_after_recompute == [None]


def test_auto_subscribe_concurrent_runs_restore_their_own_thread(kernel_context):
    manager = toestand.AutoSubscribeContextManager(lambda: None)
    t1_inside = threading.Event()
    t2_inside = threading.Event()
    t1_exited = threading.Event()
    t2_used: Set[toestand.ValueBase] = set()
    t2_watch = unittest.mock.Mock()
    restored = {}

    def t1():
        with manager:
            t1_inside.set()
            assert t2_inside.wait(5)
        restored["t1"] = (toestand.thread_local.reactive_used, toestand.thread_local.reactive_watch)
        t1_exited.set()

    def t2():
        toestand.thread_local.reactive_used = t2_used
        toestand.thread_local.reactive_watch = t2_watch
        assert t1_inside.wait(5)
        with manager:
            t2_inside.set()
            assert t1_exited.wait(5)
        restored["t2"] = (toestand.thread_local.reactive_used, toestand.thread_local.reactive_watch)

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert restored["t1"] == (None, None)
    assert restored["t2"][0] is t2_used
    assert restored["t2"][1] is t2_watch


def test_auto_subscribe_reentrant_run_restores_outer_state():
    manager = toestand.AutoSubscribeContextManager(lambda: None)
    used: Set[toestand.ValueBase] = set()
    watch = unittest.mock.Mock()
    toestand.thread_local.reactive_used = used
    toestand.thread_local.reactive_watch = watch
    try:
        with manager:
            inner_used = toestand.thread_local.reactive_used
            with manager:
                pass
            assert toestand.thread_local.reactive_used is inner_used
            assert toestand.thread_local.reactive_watch == manager.add
        assert toestand.thread_local.reactive_used is used
        assert toestand.thread_local.reactive_watch is watch
        assert toestand.thread_local.auto_subscribe_stack == []
    finally:
        toestand.thread_local.reactive_used = None
        toestand.thread_local.reactive_watch = None


def test_auto_subscribe_concurrent_runs_share_subscriptions(kernel_context):
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    x = Reactive(1)
    y = Reactive(2)
    t1_read = threading.Event()
    t2_read = threading.Event()
    t1_exited = threading.Event()

    def t1():
        with manager:
            x.value
            t1_read.set()
            assert t2_read.wait(5)
        t1_exited.set()

    def t2():
        assert t1_read.wait(5)
        with manager:
            x.value
            y.value
            t2_read.set()
            assert t1_exited.wait(5)
            # t1 did not read y, but this run did and is still in progress
            assert _listener_count(y, kernel_context.id) == 1

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    # both runs read x, but there should only be one subscription
    assert _listener_count(x, kernel_context.id) == 1
    assert _listener_count(y, kernel_context.id) == 1
    x.value = 10
    assert on_change.call_count == 1

    # a later run that only reads x removes what the previous runs did read
    with manager:
        x.value
    assert _listener_count(x, kernel_context.id) == 1
    assert _listener_count(y, kernel_context.id) == 0

    manager.unsubscribe_all()
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_root_covers_field():
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    root = Reactive(Bears(type="brown", count=1))
    count = Ref(root.fields.count)

    with manager:
        assert count.value == 1
        assert root.value.count == 1
    assert list(manager.subscribed) == [root]

    root.value = Bears(type="brown", count=2)
    assert on_change.call_count == 1
    manager.unsubscribe_all()


def test_auto_subscribe_survives_replaced_thread_local_reactive_used(kernel_context):
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    x = Reactive(1)
    y = Reactive(2)

    with manager:
        x.value
        # Mimic callers like solara.website.components.notebook that swap thread_local.reactive_used
        toestand.thread_local.reactive_used = set()
        y.value

    assert manager._runs == {}
    assert _listener_count(x, kernel_context.id) == 1
    assert _listener_count(y, kernel_context.id) == 1

    # A subsequent run that drops y must be able to unsubscribe it cleanly.
    with manager:
        x.value
    assert _listener_count(x, kernel_context.id) == 1
    assert _listener_count(y, kernel_context.id) == 0

    manager.unsubscribe_all()
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_exception_keeps_previous_subscriptions(kernel_context):
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    a = Reactive(1)
    b = Reactive(2)

    with manager:
        a.value
        b.value
    assert _listener_count(a, kernel_context.id) == 1
    assert _listener_count(b, kernel_context.id) == 1

    # A run that fails before reading b must not drop b's subscription.
    with pytest.raises(RuntimeError, match="boom"):
        with manager:
            a.value
            raise RuntimeError("boom")

    assert manager._runs == {}
    assert _listener_count(a, kernel_context.id) == 1
    assert _listener_count(b, kernel_context.id) == 1
    b.value = 20
    assert on_change.call_count == 1

    manager.unsubscribe_all()
    assert _listener_count(a, kernel_context.id) == 0
    assert _listener_count(b, kernel_context.id) == 0


def test_auto_subscribe_unsubscribe_all_prevents_concurrent_resubscribe(kernel_context):
    entered_subscribe = threading.Event()
    allow_subscribe_return = threading.Event()

    class SlowSubscribeReactive(Reactive[int]):
        def subscribe_change(self, listener, scope=None):
            entered_subscribe.set()
            assert allow_subscribe_return.wait(5)
            return super().subscribe_change(listener, scope=scope)

    manager = toestand.AutoSubscribeContextManager(lambda: None)
    x = SlowSubscribeReactive(1)

    def t_read():
        with manager:
            x.value

    def t_close():
        assert entered_subscribe.wait(5)
        manager.unsubscribe_all()
        allow_subscribe_return.set()

    _run_in_threads(kernel_context, t_read=t_read, t_close=t_close)
    assert manager.subscribed == {}
    assert manager._runs == {}
    assert manager.reactive_used is None
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_add_does_not_hold_lock_during_subscribe_change(kernel_context):
    store_lock = threading.Lock()
    t1_in_subscribe = threading.Event()
    t2_holding_store_lock = threading.Event()

    class LockingReactive(Reactive[int]):
        def subscribe_change(self, listener, scope=None):
            t1_in_subscribe.set()
            assert t2_holding_store_lock.wait(5)
            with store_lock:
                return super().subscribe_change(listener, scope=scope)

    manager = toestand.AutoSubscribeContextManager(lambda: None)
    x = LockingReactive(1)
    y = Reactive(2)

    def t1():
        with manager:
            x.value

    def t2():
        assert t1_in_subscribe.wait(5)
        with store_lock:
            t2_holding_store_lock.set()
            # Acquires manager._lock while holding store_lock; would deadlock if t1 held manager._lock
            with manager:
                y.value

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    manager.unsubscribe_all()
    assert _listener_count(x, kernel_context.id) == 0
    assert _listener_count(y, kernel_context.id) == 0


def test_auto_subscribe_root_then_field_keeps_field_subscription(kernel_context):
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    root = Reactive(Bears(type="brown", count=1))
    count = Ref(root.fields.count)

    # Sequential: run 1 reads root, run 2 reads only the field.
    with manager:
        assert root.value.count == 1
    assert list(manager.subscribed) == [root]

    with manager:
        assert count.value == 1
    assert list(manager.subscribed) == [count]

    root.value = Bears(type="brown", count=2)
    assert on_change.call_count == 1

    # Concurrent: t1 reads root and exits first; t2 reads only count and exits second.
    t1_read_root = threading.Event()
    t2_read_count = threading.Event()
    t1_exited = threading.Event()

    def t1():
        with manager:
            root.value
            t1_read_root.set()
            assert t2_read_count.wait(5)
        t1_exited.set()

    def t2():
        assert t1_read_root.wait(5)
        with manager:
            count.value
            t2_read_count.set()
            assert t1_exited.wait(5)

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert list(manager.subscribed) == [count]
    root.value = Bears(type="brown", count=3)
    assert on_change.call_count == 2

    manager.unsubscribe_all()
    assert _listener_count(root, kernel_context.id) == 0


def test_auto_subscribe_repeated_exceptions_do_not_leak_field_subscriptions(kernel_context):
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    fallback = Reactive(0)
    root = Reactive(Bears(type="brown", count=1))

    with manager:
        fallback.value

    for _ in range(4):
        with pytest.raises(RuntimeError, match="retry"):
            with manager:
                Ref(root.fields.count).value
                raise RuntimeError("retry")
        # Keeps last successful dependency (fallback) plus only the current attempt's field ref.
        assert _listener_count(fallback, kernel_context.id) == 1
        assert _listener_count(root, kernel_context.id) == 1

    manager.unsubscribe_all()
    assert _listener_count(fallback, kernel_context.id) == 0
    assert _listener_count(root, kernel_context.id) == 0


def test_valuebase_concurrent_subscribe_unsubscribe_and_fire(kernel_context, monkeypatch):
    """Concurrent subscribe, cleanup, and fire must not raise KeyError or RuntimeError."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = get_storage(Reactive(0))
    errors: List[BaseException] = []
    barrier = threading.Barrier(6)

    def subscriber_worker(use_change: bool):
        try:
            with kernel_context:
                barrier.wait(timeout=5)
                for _ in range(300):
                    if use_change:
                        unsub = store.subscribe_change(lambda _new, _old: None)
                    else:
                        unsub = store.subscribe(lambda _new: None)
                    unsub()
        except BaseException as exc:
            errors.append(exc)

    def writer_worker(worker_id: int):
        try:
            with kernel_context:
                barrier.wait(timeout=5)
                for step in range(300):
                    store.set(worker_id * 1000 + step)
        except BaseException as exc:
            errors.append(exc)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        threads = [
            threading.Thread(target=subscriber_worker, args=(False,)),
            threading.Thread(target=subscriber_worker, args=(False,)),
            threading.Thread(target=subscriber_worker, args=(True,)),
            threading.Thread(target=subscriber_worker, args=(True,)),
            threading.Thread(target=writer_worker, args=(1,)),
            threading.Thread(target=writer_worker, args=(2,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            assert not thread.is_alive()
    finally:
        sys.setswitchinterval(old_interval)

    assert errors == []
    assert _listener_count(store, kernel_context.id) == 0


def test_valuebase_listener_reentrant_subscribe_unsubscribe_during_fire(kernel_context, monkeypatch):
    """Listeners invoked by fire() must be able to subscribe, unsubscribe, and fire nested updates."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    x = Reactive(0)
    seen: List[tuple] = []
    unsub_first_holder: List[Callable[[], None]] = []
    unsub_second_holder: List[Callable[[], None]] = []

    def second_listener(new, old):
        seen.append(("second", old, new))

    def first_listener(new, old):
        seen.append(("first", old, new))
        unsub_first_holder[0]()
        unsub_second_holder.append(x.subscribe_change(second_listener))
        if new == 1:
            x.set(2)

    unsub_first_holder.append(x.subscribe_change(first_listener))
    try:
        x.set(1)
        x.set(3)
    finally:
        for unsub in unsub_second_holder:
            unsub()

    assert seen == [("first", 0, 1), ("second", 1, 2), ("second", 2, 3)]
    assert _listener_count(x, kernel_context.id) == 0


def test_valuebase_subscribe_and_cleanup_do_not_call_listener_hash_or_eq(kernel_context, monkeypatch):
    """subscribe() and cleanup() must never call user listener __hash__ or __eq__ under _listeners_lock."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    x = Reactive({"id": 1})
    # Subscribe directly on the underlying ValueBase store so listener objects are stored
    # directly even when SOLARA_STORAGE_MUTATION_DETECTION=1 wraps Reactive.subscribe.
    store = get_storage(x)
    fired: List[object] = []

    class LockingHashListener:
        def __call__(self, *args):
            fired.append(args[0])

        def __hash__(self):
            raise AssertionError("listener __hash__ must not be called by subscribe or cleanup")

        def __eq__(self, other):
            raise AssertionError("listener __eq__ must not be called by subscribe or cleanup")

    l1 = LockingHashListener()
    l2 = LockingHashListener()
    unsub1 = store.subscribe(l1)
    unsub2 = store.subscribe_change(l2)
    try:
        assert _listener_count(store, kernel_context.id) == 2
        store.set({"id": 2})
        assert len(fired) == 2

        # Cross-thread check: holding store.lock during fire() while another thread runs cleanup()
        # cannot deadlock on _listeners_lock <-> store.lock.
        in_update = threading.Event()
        allow_fire = threading.Event()
        errors: List[BaseException] = []

        def t_update():
            try:
                with kernel_context:
                    with store.lock:
                        in_update.set()
                        assert allow_fire.wait(5)
                        store.set({"id": 3})
            except BaseException as exc:
                errors.append(exc)

        def t_cleanup():
            try:
                with kernel_context:
                    assert in_update.wait(5)
                    unsub1()
                    allow_fire.set()
            except BaseException as exc:
                errors.append(exc)

        th1 = threading.Thread(target=t_update)
        th2 = threading.Thread(target=t_cleanup)
        th1.start()
        th2.start()
        th1.join(timeout=10)
        th2.join(timeout=10)
        assert not th1.is_alive()
        assert not th2.is_alive()
        assert errors == []
        assert _listener_count(store, kernel_context.id) == 1
    finally:
        unsub1()
        unsub2()
    assert _listener_count(store, kernel_context.id) == 0


def test_valuebase_fire_suspends_caller_reactive_watch(kernel_context, monkeypatch):
    """A .set() during render must not subscribe the component to reactives read by listeners."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    trigger = Reactive(0)
    unrelated = Reactive("a")
    tracked = Reactive(10)
    renders = 0

    def read_unrelated(_new, _old):
        _ = unrelated.value

    unsub = trigger.subscribe_change(read_unrelated)
    try:

        @solara.component
        def Page():
            nonlocal renders
            renders += 1
            if renders == 1:
                trigger.set(1)
            return solara.Text(f"tracked={tracked.value}")

        _, rc = solara.render(Page(), handle_error=False)
        try:
            assert renders == 1
            unrelated.value = "b"
            assert renders == 1
            tracked.value = 11
            assert renders == 2
        finally:
            rc.close()
    finally:
        unsub()


def test_valuebase_fire_restores_watch_after_listener_exception(kernel_context, monkeypatch):
    """If a listener raises during fire(), the caller's reactive_watch and reactive_used are still restored."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    x = Reactive(0)
    y = Reactive(1)
    manager = toestand.AutoSubscribeContextManager(lambda: None)

    def boom(_new, _old):
        raise RuntimeError("listener failed")

    unsub = x.subscribe_change(boom)
    try:
        with manager:
            watch_before = toestand.thread_local.reactive_watch
            used_before = toestand.thread_local.reactive_used
            with pytest.raises(RuntimeError, match="listener failed"):
                x.set(1)
            assert toestand.thread_local.reactive_watch == watch_before
            assert toestand.thread_local.reactive_used is used_before
            # Reads after the failed fire() must still subscribe normally.
            assert y.value == 1
        assert _listener_count(y, kernel_context.id) == 1
    finally:
        unsub()
        manager.unsubscribe_all()
        assert _listener_count(y, kernel_context.id) == 0


def test_valuebase_fire_nested_computed_still_tracks_own_dependencies(kernel_context, monkeypatch):
    """A Computed recomputing inside fire() still tracks its own dependencies, without leaking to the caller."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    source = Reactive(0)
    dep = Reactive(10)
    renders = 0
    computed_calls = 0

    @solara.lab.computed
    def derived():
        nonlocal computed_calls
        computed_calls += 1
        return source.value + dep.value

    assert derived.value == 10
    assert computed_calls == 1

    @solara.component
    def Page():
        nonlocal renders
        renders += 1
        if renders == 1:
            source.set(1)
        return solara.Text("ok")

    _, rc = solara.render(Page(), handle_error=False)
    try:
        assert renders == 1
        assert derived.value == 11
        assert computed_calls == 2
        # dep changes must recompute derived, but must NOT re-render Page.
        dep.value = 20
        assert derived.value == 21
        assert computed_calls == 3
        assert renders == 1
    finally:
        rc.close()


def test_valuebase_fire_releases_listener_snapshot_outside_lock(kernel_context, monkeypatch):
    """Releasing a previous context's listener snapshot must not run __del__ while holding _listeners_lock."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = get_storage(Reactive(0))
    finalized = 0

    class SelfUnsubscribingListener:
        def __init__(self):
            self.unsub: Optional[Callable[[], None]] = None

        def __call__(self, _new):
            unsub = self.unsub
            self.unsub = None
            if unsub is not None:
                unsub()

        def __del__(self):
            nonlocal finalized
            finalized += 1
            # Re-enters store._listeners_lock; would deadlock if triggered while holding _listeners_lock.
            u = store.subscribe(lambda _v: None)
            u()

    def register_listener():
        listener = SelfUnsubscribingListener()
        listener.unsub = store.subscribe(listener)

    # Register two listeners in each of two distinct contexts so the first listener's
    # last reference is held only by listeners_for_ctx (not the loop variable) when
    # ValueBase.fire() advances to the next context.
    register_listener()
    register_listener()

    @solara.component
    def Page():
        register_listener()
        register_listener()
        return solara.Text("ok")

    _, rc = solara.render(Page(), handle_error=False)
    try:
        store.set(1)
        gc.collect()
    finally:
        rc.close()

    assert finalized == 4
    assert _listener_count(store, kernel_context.id) == 0


def _run_with_timeout(target, timeout=10.0):
    """Run target in a daemon thread; fail instead of hanging the suite if it deadlocks."""
    errors: List[BaseException] = []

    def run():
        try:
            target()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), "deadlock: target did not finish in time"
    if errors:
        raise errors[0]


def test_valuebase_listeners_lock_allows_finalizer_reentry(kernel_context, monkeypatch):
    """A finalizer can run on the thread that holds _listeners_lock and (un)subscribe on the same store."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = get_storage(Reactive(0))

    def finalizer_while_locked():
        with kernel_context:
            with store._listeners_lock:
                store.subscribe(lambda _v: None)()
                store.subscribe_change(lambda _new, _old: None)()

    _run_with_timeout(finalizer_while_locked)
    assert _listener_count(store, kernel_context.id) == 0


def test_valuebase_fire_compares_contexts_outside_listeners_lock(kernel_context, monkeypatch):
    """Context.__eq__/__hash__ are Python code (a GC point that can run finalizers): fire() must not hold the lock there."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = get_storage(Reactive(0))
    original_eq = toestand.Context.__eq__
    original_hash = toestand.Context.__hash__
    lock_free_checks: List[bool] = []

    def lock_is_free() -> bool:
        acquired: List[bool] = []

        def probe():
            ok = store._listeners_lock.acquire(timeout=2)
            if ok:
                store._listeners_lock.release()
            acquired.append(ok)

        thread = threading.Thread(target=probe)
        thread.start()
        thread.join()
        return acquired == [True]

    def checking_eq(self, other):
        lock_free_checks.append(lock_is_free())
        return original_eq(self, other)

    def checking_hash(self):
        lock_free_checks.append(lock_is_free())
        return original_hash(self)

    listener = unittest.mock.Mock()
    listener2 = unittest.mock.Mock()
    unsub = store.subscribe(listener)
    unsub2 = store.subscribe_change(listener2)
    monkeypatch.setattr(toestand.Context, "__eq__", checking_eq)
    monkeypatch.setattr(toestand.Context, "__hash__", checking_hash)
    _run_with_timeout(lambda: store.fire(1, 0))
    monkeypatch.undo()
    assert lock_free_checks and all(lock_free_checks)
    listener.assert_called_once_with(1)
    listener2.assert_called_once_with(1, 0)
    unsub()
    unsub2()


def test_add_listener_entry_survives_finalizer_reentry():
    """A finalizer may create the scope's set, or prune it from the dict, between our dict lookups."""
    entry = toestand._ListenerEntry(lambda _v: None, None)
    other = toestand._ListenerEntry(lambda _v: None, None)

    class CreatesSetOnFirstGet(dict):
        calls = 0

        def get(self, key, default=None):
            self.calls += 1
            result = super().get(key, default)
            if self.calls == 1:
                # finalizer subscribes right after our lookup: setdefault must not overwrite its set
                super().__setitem__(key, {other})
            return result

    listeners: Dict[str, Set] = CreatesSetOnFirstGet()
    toestand._add_listener_entry(listeners, "k", entry)
    assert dict.get(listeners, "k") == {entry, other}

    class PrunesSetOnFirstGet(dict):
        calls = 0

        def get(self, key, default=None):
            self.calls += 1
            result = super().get(key, default)
            if self.calls == 1:
                # finalizer unsubscribes the last entry and prunes the set we just looked up
                super().pop(key)
            return result

    listeners = PrunesSetOnFirstGet(k=set())
    toestand._add_listener_entry(listeners, "k", entry)
    assert dict.get(listeners, "k") == {entry}


def test_valuebase_gc_finalizer_unsubscribe_during_fire_does_not_deadlock(kernel_context, monkeypatch):
    """Cyclic garbage whose __del__ unsubscribes, collected at arbitrary points while another thread fires."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    store = Reactive(0)

    class Watcher:
        def __init__(self):
            self.unsub = store.subscribe(lambda _v: None)
            self.cycle = self  # only the cyclic GC frees it

        def __del__(self):
            self.unsub()

    stop = threading.Event()
    errors: List[BaseException] = []

    def guard(target):
        def run():
            try:
                with kernel_context:
                    target()
            except BaseException as error:
                errors.append(error)

        return run

    def firer():
        unsubs = [store.subscribe(lambda _v: None) for _ in range(100)]
        i = 0
        while not stop.is_set():
            i += 1
            store.value = i
        for unsub in unsubs:
            unsub()

    def garbage_maker():
        while not stop.is_set():
            Watcher()

    threshold = gc.get_threshold()
    gc.set_threshold(50)
    threads = [threading.Thread(target=guard(f), daemon=True) for f in (firer, garbage_maker)]
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            # a deadlocked thread holds the store's lock forever: this probe would block too
            def probe():
                with kernel_context:
                    store.subscribe(lambda _v: None)()

            _run_with_timeout(probe, timeout=5)
            time.sleep(0.05)
    finally:
        stop.set()
        for thread in threads:
            thread.join(5)
        gc.set_threshold(*threshold)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    gc.collect()
    assert _listener_count(store, kernel_context.id) == 0


def test_auto_subscribe_finalizer_unsubscribe_all_during_exit(kernel_context, monkeypatch):
    """A finalizer that closes the manager on the thread that runs __exit__ must not deadlock or raise."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    manager = toestand.AutoSubscribeContextManager(lambda: None)
    x = Reactive(1)
    fake_unsubscribe = unittest.mock.Mock()

    class ClosesManagerOnHash:
        armed = False

        def __hash__(self):
            if self.armed:
                self.armed = False
                manager.unsubscribe_all()  # e.g. __del__ of the owner, run by the GC mid-comprehension
            return id(self)

    fake = ClosesManagerOnHash()

    def run():
        with kernel_context:
            with manager:
                x.value
            manager.subscribed[cast(toestand.ValueBase, fake)] = fake_unsubscribe
            fake.armed = True
            with manager:
                pass  # reads nothing: __exit__ hashes fake while computing what to drop

    _run_with_timeout(run)
    assert manager._closed
    assert manager.subscribed == {}
    fake_unsubscribe.assert_called_once_with()
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_older_run_exiting_last_keeps_newer_run_dependencies(kernel_context, monkeypatch):
    """A run that started before the newest completed run read outdated dependencies and must not prune the newer ones."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    x = Reactive(1)
    y = Reactive(2)
    t1_read = threading.Event()
    t2_exited = threading.Event()

    def t1():
        with manager:
            x.value  # the old branch
            t1_read.set()
            assert t2_exited.wait(5)

    def t2():
        assert t1_read.wait(5)
        with manager:
            y.value  # the new branch, this run starts later but exits first
        t2_exited.set()

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert _listener_count(y, kernel_context.id) == 1
    y.value = 3
    assert on_change.call_count == 1
    # the outdated dependency stays until a newer run completes
    assert _listener_count(x, kernel_context.id) == 1

    with manager:
        y.value
    assert _listener_count(x, kernel_context.id) == 0
    assert _listener_count(y, kernel_context.id) == 1
    manager.unsubscribe_all()
    assert _listener_count(y, kernel_context.id) == 0


def test_auto_subscribe_older_run_exiting_last_keeps_newer_field_subscription(kernel_context, monkeypatch):
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    root = Reactive(Bears(type="brown", count=1))
    count = Ref(root.fields.count)
    t1_read = threading.Event()
    t2_exited = threading.Event()

    def t1():
        with manager:
            root.value
            t1_read.set()
            assert t2_exited.wait(5)

    def t2():
        assert t1_read.wait(5)
        with manager:
            count.value
        t2_exited.set()

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert count in manager.subscribed
    root.value = Bears(type="brown", count=2)
    assert on_change.call_count >= 1
    manager.unsubscribe_all()
    assert _listener_count(root, kernel_context.id) == 0


def test_auto_subscribe_reentrant_run_keeps_outer_and_inner_dependencies(kernel_context, monkeypatch):
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    manager = toestand.AutoSubscribeContextManager(lambda: None)
    a, b, c = Reactive(1), Reactive(2), Reactive(3)
    with manager:
        a.value
        with manager:
            b.value
        c.value
    assert set(manager.subscribed) == {a, b, c}
    manager.unsubscribe_all()
    assert manager.subscribed == {}


def test_computed_older_overlapping_run_does_not_drop_newer_dependency(kernel_context, monkeypatch):
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    flag, x, y = Reactive(True), Reactive(0), Reactive(0)
    in_f, release = threading.Event(), threading.Event()

    @solara.lab.computed
    def c():
        if flag.value:
            value = ("x", x.value)
            if threading.current_thread().name == "slow":
                in_f.set()
                release.wait(5)
            return value
        return ("y", y.value)

    assert c.value == ("x", 0)

    def slow():
        x.value = 1  # recompute 1 reads flag=True and x, blocks inside c

    def fast():
        assert in_f.wait(5)
        flag.value = False  # recompute 2 reads flag=False and y, exits first
        release.set()

    _run_in_threads(kernel_context, slow=slow, fast=fast)
    y.value = 42
    assert c.value == ("y", 42)


def test_auto_subscribe_exit_revalidates_after_finalizer_reentrant_recompute(kernel_context, monkeypatch):
    """A finalizer that recomputes the Computed while __exit__ computes what to drop must not make it drop the new dependency."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    flag, x, y = Reactive(False), Reactive(0), Reactive(0)

    @solara.lab.computed
    def c():
        if flag.value:
            return ("x", x.value)
        return ("y", y.value)

    class SwitchesBranchOnHash:
        armed = False

        def __hash__(self):
            if self.armed:
                self.armed = False
                flag.value = False  # e.g. __del__ run by the GC: recomputes c, which reads y again
            return id(self)

    fake = SwitchesBranchOnHash()
    fake_unsubscribe = unittest.mock.Mock()

    def run():
        with kernel_context:
            assert c.value == ("y", 0)
            manager = cast(toestand.Computed, c)._auto_subscriber.value
            assert set(manager.subscribed) == {flag, y}
            # fake first: __exit__ hashes it before it gets to y
            manager.subscribed = {cast(toestand.ValueBase, fake): fake_unsubscribe, **manager.subscribed}
            fake.armed = True
            # this recompute reads flag=True and x, and would drop y; while it computes that, the
            # finalizer runs a newer recompute that reads y again
            flag.value = True
            assert y in manager.subscribed
            assert x not in manager.subscribed
            y.value = 42
            assert c.value == ("y", 42)

    _run_with_timeout(run)
    fake_unsubscribe.assert_called_once_with()
    assert _listener_count(y, kernel_context.id) == 1
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_add_rechecks_closed_after_reentrant_unsubscribe_all(kernel_context, monkeypatch):
    """A finalizer that closes the manager while add() inserts must not leave an orphaned subscription."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    manager = toestand.AutoSubscribeContextManager(lambda: None)

    class ClosesManagerOnHash(Reactive):
        armed = False

        def subscribe_change(self, listener, scope=None):
            unsubscribe = super().subscribe_change(listener)
            self.armed = True  # the next hash is in add()'s second locked block
            return unsubscribe

        def __hash__(self) -> int:  # type: ignore[override]
            if self.armed:
                self.armed = False
                manager.unsubscribe_all()  # e.g. __del__ of the owner, run by the GC
            return id(self)

    store = ClosesManagerOnHash(1)

    def run():
        with kernel_context:
            manager.add(store)

    _run_with_timeout(run)
    assert manager._closed
    assert manager.subscribed == {}
    assert _listener_count(store, kernel_context.id) == 0


def test_auto_subscribe_older_success_keeps_newer_failed_run_dependencies(kernel_context, monkeypatch):
    """An older run that succeeds after a newer run raised must not prune what the newer run read."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    x, y, z = Reactive(1), Reactive(2), Reactive(3)
    t1_read = threading.Event()
    t2_exited = threading.Event()

    def t1():
        with manager:
            x.value  # seq 1, outdated
            t1_read.set()
            assert t2_exited.wait(5)

    def t2():
        assert t1_read.wait(5)
        with pytest.raises(ValueError):
            with manager:
                y.value  # seq 2, newer, raises
                raise ValueError("boom")
        t2_exited.set()

    _run_in_threads(kernel_context, t1=t1, t2=t2)
    assert y in manager.subscribed
    assert _listener_count(y, kernel_context.id) == 1
    y.value = 20
    assert on_change.call_count == 1

    with manager:
        z.value  # seq 3 succeeds and is newer than the failed run
    assert set(manager.subscribed) == {z}
    assert _listener_count(x, kernel_context.id) == 0
    assert _listener_count(y, kernel_context.id) == 0
    manager.unsubscribe_all()
    assert _listener_count(z, kernel_context.id) == 0


def test_auto_subscribe_exit_revalidates_during_pop_reentry(kernel_context, monkeypatch):
    """A finalizer that recomputes the Computed while __exit__ pops what to drop must not make it drop the new dependency."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    flag, x, y = Reactive(False), Reactive(0), Reactive(0)

    @solara.lab.computed
    def c():
        if flag.value:
            return ("x", x.value)
        return ("y", y.value)

    class SwitchesBranchOnSecondHash(Reactive):
        hashes_until_fire = 0

        def __hash__(self) -> int:  # type: ignore[override]
            if self.hashes_until_fire:
                self.hashes_until_fire -= 1
                if not self.hashes_until_fire:
                    flag.value = False  # e.g. __del__ run by the GC: recomputes c, which reads y again
            return id(self)

    fake = SwitchesBranchOnSecondHash(0)
    fake_unsubscribe = unittest.mock.Mock()

    def run():
        with kernel_context:
            assert c.value == ("y", 0)
            manager = cast(toestand.Computed, c)._auto_subscriber.value
            assert set(manager.subscribed) == {flag, y}
            # fake first: __exit__ pops it before it gets to y
            manager.subscribed = {cast(toestand.ValueBase, fake): fake_unsubscribe, **manager.subscribed}
            # the first hash computes what to drop, the second pops it
            fake.hashes_until_fire = 2
            # this recompute reads flag=True and x, and would drop y; while it pops, the finalizer
            # runs a newer recompute that reads y again
            flag.value = True
            assert fake.hashes_until_fire == 0
            assert y in manager.subscribed
            assert x not in manager.subscribed
            y.value = 42
            assert c.value == ("y", 42)

    _run_with_timeout(run)
    fake_unsubscribe.assert_called_once_with()
    assert _listener_count(y, kernel_context.id) == 1
    assert _listener_count(x, kernel_context.id) == 0


def test_auto_subscribe_add_existing_bumps_version_for_suspended_exit(kernel_context, monkeypatch):
    """A finalizer that reads an already subscribed reactive through the outer run while a nested run exits must keep it."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    x, y = Reactive(1), Reactive(2)

    class ReadsYOnHash:
        armed = False

        def __hash__(self):
            if self.armed:
                self.armed = False
                y.value  # e.g. __del__ run by the GC, the outer run is the active one again
            return id(self)

    fake = ReadsYOnHash()
    fake_unsubscribe = unittest.mock.Mock()

    def run():
        with kernel_context:
            with manager:
                y.value
            assert set(manager.subscribed) == {y}
            with manager:
                x.value
                manager.subscribed = {cast(toestand.ValueBase, fake): fake_unsubscribe, **manager.subscribed}
                fake.armed = True
                with manager:
                    pass  # reads nothing: __exit__ hashes fake while computing what to drop
                assert not fake.armed
                assert y in manager.subscribed
            assert set(manager.subscribed) == {x, y}

    _run_with_timeout(run)
    fake_unsubscribe.assert_called_once_with()
    assert _listener_count(y, kernel_context.id) == 1
    y.value = 3
    assert on_change.call_count == 1
    manager.unsubscribe_all()
    assert _listener_count(x, kernel_context.id) == 0
    assert _listener_count(y, kernel_context.id) == 0


@pytest.mark.parametrize("fire_on_hash", [1, 2])
def test_auto_subscribe_add_reentrant_insert_does_not_overwrite_cleanup(kernel_context, monkeypatch, fire_on_hash):
    """A finalizer that subscribes the same reactive while add() inserts it must not get its cleanup overwritten."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    manager = toestand.AutoSubscribeContextManager(lambda: None)

    class AddsItselfOnHash(Reactive):
        hashes_until_fire = 0
        fired = False

        def subscribe_change(self, listener, scope=None):
            unsubscribe = super().subscribe_change(listener)
            if not self.fired:
                # count the hashes in add()'s second locked block, where it inserts the cleanup
                self.hashes_until_fire = fire_on_hash
            return unsubscribe

        def __hash__(self) -> int:  # type: ignore[override]
            if self.hashes_until_fire:
                self.hashes_until_fire -= 1
                if not self.hashes_until_fire:
                    self.fired = True
                    manager.add(self)  # e.g. __del__ run by the GC, subscribes the same reactive
            return id(self)

    store = AddsItselfOnHash(1)

    def run():
        with kernel_context:
            manager.add(store)

    _run_with_timeout(run)
    assert list(manager.subscribed) == [store]
    assert _listener_count(store, kernel_context.id) == 1
    manager.unsubscribe_all()
    assert _listener_count(store, kernel_context.id) == 0


def test_auto_subscribe_exit_releases_old_last_succeeded_outside_lock(kernel_context, monkeypatch):
    """Replacing _last_succeeded in __exit__ must not run __del__ before pruning validates commit_version."""
    monkeypatch.setattr(toestand, "_using_solara_server", lambda: True)
    on_change = unittest.mock.Mock()
    manager = toestand.AutoSubscribeContextManager(on_change)
    root = Reactive(Bears(type="brown", count=1))
    x = Reactive(0)
    y = Reactive(0)
    finalized = False

    class FinalizingField(toestand.ReactiveField):
        def __del__(self):
            nonlocal finalized
            finalized = True
            # Starts a newer run reading y; if this ran while _last_succeeded was replaced
            # under the lock (before commit_version), the outer exit would prune y.
            with manager:
                y.value

    def run_initial():
        field = FinalizingField(cast(toestand.FieldBase, root.fields.count))
        with manager:
            field.value
            root.value
            y.value

    def run():
        with kernel_context:
            run_initial()
            # Run 2 reads only x; replacing _last_succeeded must keep the old set alive until
            # after _lock is released, so FinalizingField.__del__ runs after Run 2's pruning.
            with manager:
                x.value
            gc.collect()
            assert finalized
            assert y in manager.subscribed
            y.value = 10
            assert on_change.call_count == 1
            manager.unsubscribe_all()

    _run_with_timeout(run)
    assert _listener_count(y, kernel_context.id) == 0
    assert _listener_count(x, kernel_context.id) == 0
    assert _listener_count(root, kernel_context.id) == 0
