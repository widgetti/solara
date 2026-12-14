import inspect
import unittest.mock

import pytest

import solara


def test_component_vue_basic():
    @solara._component_vue("component_vue_test.vue")
    def ComponentVueTest(value: int, name: str = "World"):
        pass

    box, rc = solara.render(ComponentVueTest(value=1))
    widget = box.children[0]
    assert widget.value == 1
    assert widget.name == "World"
    rc.render(ComponentVueTest(value=2, name="Universe"))
    assert widget.value == 2
    assert widget.name == "Universe"


@pytest.mark.parametrize("use_tags", [True, False])
def test_component_vue_basic_with_custom_serializer(use_tags: bool):
    if use_tags:

        @solara._component_vue("component_vue_test.vue", tags={"value": {"to_json": lambda x, w: str(x), "from_json": lambda x, w: int(x)}})
        def ComponentVueTest(value: int, name: str = "World"):
            pass
    else:

        @solara._component_vue("component_vue_test.vue", to_json={"value": lambda x, w: str(x)}, from_json={"value": lambda x, w: int(x)})
        def ComponentVueTest(value: int, name: str = "World"):
            pass

    box, rc = solara.render(ComponentVueTest(value=1))
    widget = box.children[0]
    assert widget.value == 1
    assert widget.name == "World"

    state = widget.get_state()
    assert state["value"] == "1"
    assert state["name"] == "World"

    state["value"] = "2"
    state["name"] = "Universe"
    widget.set_state(state)
    assert widget.value == 2
    assert widget.name == "Universe"


def test_component_vue_callback():
    mock = unittest.mock.Mock()

    @solara._component_vue("component_vue_test.vue")
    def ComponentVueTest(value: int, on_value=None):
        pass

    box, rc = solara.render(ComponentVueTest(value=1, on_value=mock))
    widget = box.children[0]
    assert widget.value == 1
    mock.assert_not_called()
    widget.value = 2
    mock.assert_called_once_with(2)
    widget.value = 3
    mock.assert_called_with(3)


def test_component_vue_event():
    mock = unittest.mock.Mock()

    @solara._component_vue("component_vue_test.vue")
    def ComponentVueTest(event_foo=None):
        pass

    box, rc = solara.render(ComponentVueTest(event_foo=mock), handle_error=False)
    widget = box.children[0]
    mock.assert_not_called()
    widget._handle_event(None, {"event": "foo", "data": 42}, None)
    mock.assert_called_once_with(42)
    widget._handle_event(None, {"event": "foo", "data": 42}, [b"bar"])
    mock.assert_called_with(42, [b"bar"])

    widget._handle_event(None, {"event": "event_foo", "data": 43}, [b"bar2"])
    mock.assert_called_with(43, [b"bar2"])


def test_component_vue_esm_argument_validation():
    import ipyvue

    with pytest.raises(TypeError, match="either vue_path or esm_module"):
        solara.component_vue()

    with pytest.raises(TypeError, match="either vue_path or esm_module"):
        solara.component_vue("component_vue_test.vue", esm_module="my-components")

    if not hasattr(ipyvue, "define_module"):
        with pytest.raises(RuntimeError, match="ES module support"):
            solara.component_vue(esm_module="my-components")


@pytest.mark.parametrize("name", ["open", "keys", "send", "on_msg"])
def test_component_vue_argument_name_of_widget_attribute(name):
    # a trait with such a name replaces an attribute of the widget, e.g. `open` made the widget creation fail
    # with TypeError: 'list' object is not callable
    def ComponentVueTest(**kwargs):
        pass

    parameters = [inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None)]
    ComponentVueTest.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match=f"Argument '{name}' of 'ComponentVueTest' .* rename it, e.g. to '{name}_'"):
        solara._component_vue("component_vue_test.vue")(ComponentVueTest)


def test_component_vue_argument_names_still_allowed():
    mock = unittest.mock.Mock()

    # focus is only a method of DOMWidget, and on_open_ is a callback, not a trait
    @solara._component_vue("component_vue_test.vue")
    def ComponentVueTest(open_, on_open_=None, focus=False):
        pass

    box, rc = solara.render(ComponentVueTest(open_=[1], on_open_=mock, focus=True), handle_error=False)
    widget = box.children[0]
    assert widget.open_ == [1]
    assert widget.focus is True
    widget.open_ = [1, 2]
    mock.assert_called_once_with([1, 2])

    # a close trait is supported by reacton
    @solara._component_vue("component_vue_test.vue")
    def ComponentVueTestClose(close=False):
        pass
